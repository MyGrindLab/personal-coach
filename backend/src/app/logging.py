"""structlog JSON logging with secret/PII redaction (design section 8).

Values under keys that look like secrets (`api_key`, `authorization`, `token`,
`initData`, `secret`, ...) and under content keys (`text`, `content`, ...) are
replaced before rendering, recursively. Never pass message or document text to
a logger in the first place; the content-key redaction is a backstop.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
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


def redact_processor(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """Redact sensitive keys anywhere in the event (the `event` message itself is kept)."""
    return {
        key: value if key == "event" else (REDACTED if _is_sensitive_key(key) else _redact(value))
        for key, value in event_dict.items()
    }


def configure_logging(level: str = "INFO", *, json: bool = True) -> None:
    """Idempotent; call once at process start (api, bot, worker)."""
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
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    # stdlib loggers (uvicorn, aiogram, sqlalchemy) go to stdout at the same level.
    logging.basicConfig(level=log_level, stream=sys.stdout, format="%(message)s", force=True)


def get_logger(name: str | None = None) -> FilteringBoundLogger:
    logger: FilteringBoundLogger = structlog.get_logger(name)
    return logger
