"""structlog JSON logging with secret/PII redaction (design section 8).

Values under keys that look like secrets (`api_key`, `authorization`, `token`,
`initData`, `secret`, ...) and under content keys (`text`, `content`, ...) are
replaced before rendering, recursively. Never pass message or document text to
a logger in the first place; the content-key redaction is a backstop.

Key-based redaction can't see a secret quoted inside a free-form string (an exception
message in a rendered traceback, the event text, a stdlib log line). So after formatting,
every string is also run through `scrub()`: secret-looking patterns (OpenAI `sk-...`, JWTs and
`Bearer ...`, Telegram bot tokens, `tma <initData>` / initData `hash=` query strings,
`api_key=...`) plus any value registered with `register_secret()` (user API keys passing
through the provider factories, the bot token, the encryption keys).
"""

from __future__ import annotations

import logging
import re
import sys
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from typing import Any

import structlog
from structlog.typing import EventDict, FilteringBoundLogger, WrappedLogger

REDACTED = "[REDACTED]"

_SECRET_KEY_RE = re.compile(
    r"api[_-]?key|authorization|token|init[_-]?data|secret|password|bearer|cookie",
    re.IGNORECASE,
)
_CONTENT_KEYS = frozenset({"text", "content", "message_text", "document_text", "body_text"})


def _is_sensitive_key(key: str) -> bool:
    return bool(_SECRET_KEY_RE.search(key)) or key.lower() in _CONTENT_KEYS


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            k: (REDACTED if isinstance(k, str) and _is_sensitive_key(k) else _redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_redact(item) for item in value]
    return value


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # OpenAI keys: sk-..., sk-proj-..., sk-svcacct-...
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REDACTED),
    # JWTs (Garmin bearers and the like).
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), REDACTED),
    # Authorization schemes: `Bearer <token>`, `tma <initData>`.
    (re.compile(r"\b(bearer|tma)\s+[^\s\"',;]+", re.IGNORECASE), rf"\1 {REDACTED}"),
    # Telegram bot token: <bot id>:<35-char secret> (also inside api.telegram.org/bot<token>/).
    (re.compile(r"\d{5,}:[A-Za-z0-9_-]{30,}"), REDACTED),
    # initData / query-string fields and `api_key=...` / `"api_key": "..."` fragments.
    (
        re.compile(
            r"\b(hash|signature|query_id|init_?data|api[_-]?key|token|secret|password)"
            r"(\\?[\"']?\s*[=:]\s*\\?[\"']?)[^\s\"'&,;\\]{4,}",
            re.IGNORECASE,
        ),
        rf"\1\2{REDACTED}",
    ),
    # initData `user=` field (URL-encoded or raw JSON object).
    (re.compile(r"\buser=(%7B|\{)[^&\s\"']*", re.IGNORECASE), f"user={REDACTED}"),
)

_MIN_KNOWN_SECRET_LEN = 8
_MAX_KNOWN_SECRETS = 512
_known_secrets: OrderedDict[str, None] = OrderedDict()


def register_secret(*values: str | None) -> None:
    """Remember secret values held in-process so `scrub()` removes them verbatim.

    Bounded (LRU); short values are ignored to avoid shredding ordinary words.
    """
    for value in values:
        if not value or len(value) < _MIN_KNOWN_SECRET_LEN:
            continue
        _known_secrets[value] = None
        _known_secrets.move_to_end(value)
        while len(_known_secrets) > _MAX_KNOWN_SECRETS:
            _known_secrets.popitem(last=False)


def scrub(text: str) -> str:
    """Remove known and secret-looking values from free-form text."""
    for known in list(_known_secrets):
        if known in text:
            text = text.replace(known, REDACTED)
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _scrub_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, Mapping):
        return {k: _scrub_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub_value(item) for item in value]
    return value


def scrub_processor(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """Scrub every string (incl. `event` and the rendered `exception`); runs after formatting."""
    return {key: _scrub_value(value) for key, value in event_dict.items()}


def _scrub_arg(value: object) -> object:
    """Scrub one log-call argument; non-strings are replaced only if their text had a secret."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    text = str(value)
    cleaned = scrub(text)
    return value if cleaned == text else cleaned


class ScrubFilter(logging.Filter):
    """Handler filter for stdlib loggers (uvicorn, aiogram, ...): pre-renders the message and
    traceback and scrubs them, so the handler's formatter only sees clean text."""

    _formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        # Scrub the format string and each argument, but keep ``args`` in place: some
        # formatters (uvicorn's AccessFormatter) unpack ``record.args`` themselves and
        # crash with "cannot unpack non-iterable NoneType" if it is flattened away.
        if isinstance(record.msg, str):
            record.msg = scrub(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub_arg(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _scrub_arg(v) for k, v in record.args.items()}
        if record.exc_info and not record.exc_text:
            record.exc_text = self._formatter.formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = scrub(record.exc_text)
        if record.stack_info:
            record.stack_info = scrub(record.stack_info)
        return True


def _install_stdlib_scrubber() -> None:
    loggers: list[logging.Logger] = [logging.getLogger()]
    loggers += [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger)
    ]
    for logger in loggers:
        for handler in logger.handlers:
            if not any(isinstance(f, ScrubFilter) for f in handler.filters):
                handler.addFilter(ScrubFilter())


def redact_processor(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """Redact sensitive keys anywhere in the event (the `event` message itself is kept)."""
    return {
        key: value if key == "event" else (REDACTED if _is_sensitive_key(key) else _redact(value))
        for key, value in event_dict.items()
    }


def configure_logging(
    level: str = "INFO", *, json: bool = True, secrets: Iterable[str] = ()
) -> None:
    """Idempotent; call once at process start (api, bot, worker).

    `secrets`: process-wide secret values (bot token, encryption keys) to scrub verbatim.
    """
    register_secret(*secrets)
    log_level = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
    renderer: Any = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if json
        else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redact_processor,
            scrub_processor,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    # stdlib loggers (uvicorn, aiogram, sqlalchemy) go to stdout at the same level.
    logging.basicConfig(level=log_level, stream=sys.stdout, format="%(message)s", force=True)
    # Also covers handlers configured before us (uvicorn's own loggers log the re-raised
    # exception of a 500 with its traceback).
    _install_stdlib_scrubber()


def get_logger(name: str | None = None) -> FilteringBoundLogger:
    logger: FilteringBoundLogger = structlog.get_logger(name)
    return logger
