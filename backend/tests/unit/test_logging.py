from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest
import structlog

from app.logging import REDACTED, configure_logging, get_logger, redact_processor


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
