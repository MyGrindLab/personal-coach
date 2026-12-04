"""`python -m app.bot` idles (no crash, no restart loop) when it can't or mustn't run."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from app.bot import __main__ as entry
from app.config import get_settings


@dataclass
class _Run:
    events: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    idled: int = 0

    def error(self, event: str, **kw: Any) -> None:
        self.events.append(("error", event, kw))

    def warning(self, event: str, **kw: Any) -> None:
        self.events.append(("warning", event, kw))

    def info(self, event: str, **kw: Any) -> None:
        self.events.append(("info", event, kw))


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> _Run:
    state = _Run()

    async def fake_idle() -> None:
        state.idled += 1

    def forbidden(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("must not touch the bot or the DB while idle")

    monkeypatch.setattr(entry, "log", state)
    monkeypatch.setattr(entry, "_idle", fake_idle)
    monkeypatch.setattr(entry, "configure_logging", lambda *a, **kw: None)
    monkeypatch.setattr(entry, "make_bot", forbidden)
    monkeypatch.setattr(entry, "get_engine", forbidden)
    return state


async def _main_idles(run: _Run) -> tuple[str, dict[str, Any]]:
    get_settings.cache_clear()
    await entry.main()
    assert run.idled == 1
    [(level, event, kw)] = run.events
    assert event == "bot.idle"
    return level, kw


async def test_webhook_without_secret_idles(monkeypatch: pytest.MonkeyPatch, run: _Run) -> None:
    monkeypatch.setenv("BOT_MODE", "webhook")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    level, kw = await _main_idles(run)
    assert level == "error"
    assert "TELEGRAM_WEBHOOK_SECRET" in kw["reason"]


async def test_webhook_with_http_base_idles(monkeypatch: pytest.MonkeyPatch, run: _Run) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "hook_secret_1")
    monkeypatch.setenv("MINI_APP_URL", "http://localhost:5173")
    monkeypatch.delenv("WEBHOOK_BASE_URL", raising=False)
    level, kw = await _main_idles(run)
    assert level == "error"
    assert kw["reason"].startswith("MINI_APP_URL")
    assert "hook_secret_1" not in repr(run.events)


async def test_e2e_idles(monkeypatch: pytest.MonkeyPatch, run: _Run) -> None:
    monkeypatch.setenv("APP_ENV", "e2e")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "hook_secret_1")
    level, _ = await _main_idles(run)
    assert level == "warning"


async def test_no_token_idles(monkeypatch: pytest.MonkeyPatch, run: _Run) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    level, kw = await _main_idles(run)
    assert level == "warning"
    assert "TELEGRAM_BOT_TOKEN" in kw["reason"]


async def test_polling_mode_needs_no_webhook_settings(
    monkeypatch: pytest.MonkeyPatch, run: _Run
) -> None:
    monkeypatch.setenv("BOT_MODE", "polling")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    get_settings.cache_clear()
    assert entry._idle_reason(get_settings()) is None
