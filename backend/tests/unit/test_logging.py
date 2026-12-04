from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest
import structlog

from app.logging import (
    REDACTED,
    configure_logging,
    get_logger,
    redact_processor,
    register_secret,
    scrub,
)


def test_redacts_secret_and_content_keys_recursively() -> None:
    event = {
        "event": "credentials.saved",
        "api_key": "sk-live-123",
        "Authorization": "tma query_id=...",
        "initData": "user=...",
        "bearer_token": "abc",
        "user_id": 42,
        "payload": {"secret": "x", "nested": [{"text": "у меня болит грудь"}], "ok": 1},
    }
    out = redact_processor(None, "info", event)
    assert out["event"] == "credentials.saved"
    assert out["api_key"] == REDACTED
    assert out["Authorization"] == REDACTED
    assert out["initData"] == REDACTED
    assert out["bearer_token"] == REDACTED
    assert out["user_id"] == 42
    assert out["payload"]["secret"] == REDACTED
    assert out["payload"]["nested"][0]["text"] == REDACTED
    assert out["payload"]["ok"] == 1


@pytest.fixture
def _restore_logging() -> Iterator[None]:
    yield
    # configure_logging bound the captured stdout; don't leak it into later tests.
    structlog.reset_defaults()
    logging.basicConfig(force=True)


@pytest.mark.usefixtures("_restore_logging")
def test_json_output_never_contains_secret(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    get_logger("test").info("garmin.exchange", api_key="SUPERSECRET", user_id=1)
    line = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "garmin.exchange"
    assert record["api_key"] == REDACTED
    assert "SUPERSECRET" not in line


BOT_TOKEN = "123456789:AAHfY3kq_ZxW-abcdefghijklmnopqrstuv"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Incorrect API key provided: sk-proj-SECRETSECRET-abcd1234", "sk-proj-SECRETSECRET"),
        ("bad key sk-abcdefghijklmnopqrstuvwx", "sk-abcdefghijklmnopqrstuvwx"),
        (f"Authorization: Bearer {JWT}", JWT),
        (f"token expired: {JWT}", JWT),
        ("Authorization: Bearer opaque-garmin-token-123", "opaque-garmin-token-123"),
        (f"POST https://api.telegram.org/bot{BOT_TOKEN}/getMe failed", BOT_TOKEN),
        (f"token {BOT_TOKEN} rejected", BOT_TOKEN),
        ("Authorization: tma query_id=AAH&user=%7B%22id%22%3A1%7D&hash=abc", "query_id=AAH"),
        ("initData query_id=AAHx&auth_date=1&hash=0f9e8d7c6b5a49382716", "0f9e8d7c6b5a4938"),
        ("user=%7B%22id%22%3A42%2C%22first_name%22%3A%22Ann%22%7D&auth_date=1", "first_name"),
        ("api_key=garmin-abcdef123456 rejected", "garmin-abcdef123456"),
        ('{"api_key": "garmin-abcdef123456"}', "garmin-abcdef123456"),
    ],
)
def test_scrub_removes_secret_patterns(text: str, secret: str) -> None:
    out = scrub(text)
    assert secret not in out
    assert REDACTED in out


def test_scrub_keeps_ordinary_text() -> None:
    text = "plan.generated user_id=42 at 12:30:00 duration=45 sk-short"
    assert scrub(text) == text


def test_scrub_removes_registered_values() -> None:
    register_secret("garmin-opaque-KEY-777", "short", None)
    assert scrub("exchange failed for garmin-opaque-KEY-777") == f"exchange failed for {REDACTED}"
    assert scrub("short") == "short"  # too short to register


@pytest.mark.usefixtures("_restore_logging")
def test_traceback_and_event_are_scrubbed(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", secrets=[BOT_TOKEN])
    log = get_logger("test")
    try:
        raise RuntimeError(f"provider said: sk-proj-SECRETSECRET-abcd1234 / {JWT}")
    except RuntimeError:
        log.exception("api.unhandled_error")
    log.error(f"bot {BOT_TOKEN} failed", exc_info=ValueError(BOT_TOKEN))
    out = capsys.readouterr().out
    assert "api.unhandled_error" in out
    assert "RuntimeError" in out  # the traceback is still useful
    for secret in ("SECRETSECRET", JWT, BOT_TOKEN, "AAHfY3kq"):
        assert secret not in out


@pytest.mark.usefixtures("_restore_logging")
def test_stdlib_tracebacks_are_scrubbed(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    try:
        raise RuntimeError("Incorrect API key: sk-proj-SECRETSECRET-abcd1234")
    except RuntimeError:
        logging.getLogger("uvicorn.error").exception("Exception in %s", "ASGI application")
    out = capsys.readouterr().out
    assert "Exception in ASGI application" in out
    assert "RuntimeError" in out
    assert "SECRETSECRET" not in out


def test_uvicorn_access_log_keeps_args_and_is_scrubbed() -> None:
    """Regression: the scrub filter set ``record.args = None``, and uvicorn's AccessFormatter
    (which unpacks ``record.args``) crashed with "cannot unpack non-iterable NoneType" on
    every request."""
    from uvicorn.logging import AccessFormatter

    from app.logging import ScrubFilter

    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:5000", "GET", "/api/v1/x?key=sk-proj-SECRETSECRET-abcd1234", "1.1", 200),
        exc_info=None,
    )
    assert ScrubFilter().filter(record) is True
    assert isinstance(record.args, tuple)

    line = AccessFormatter(fmt='%(client_addr)s "%(request_line)s" %(status_code)s').format(record)
    assert "GET /api/v1/x" in line
    assert "200" in line
    assert "sk-proj-SECRETSECRET" not in line
