"""Webhook mode: the aiohttp app (secret check, dispatch, healthz), webhook registration,
and polling mode removing the webhook first. Only loopback sockets; Telegram is never hit."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from aiogram import Bot
from aiogram.methods import DeleteWebhook, SetChatMenuButton, SetMyCommands, SetWebhook
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.bot.app import build_dispatcher
from app.bot.webhook import build_webhook_app, register_webhook, run_polling
from app.config import Settings
from tests.integration.bot.conftest import (
    ALLOWED_ID,
    TEST_TOKEN,
    BotHarness,
    RecordingSession,
    make_user,
)

SECRET = "hook_Secret-123"
HEADER = "X-Telegram-Bot-Api-Secret-Token"

# The marker replaces the CLI allow-list: keep postgres (db fixture), add loopback (TestServer).
pytestmark = pytest.mark.allow_hosts(["postgres", "127.0.0.1"])


def _update(text: str, uid: int = ALLOWED_ID) -> dict[str, Any]:
    return {
        "update_id": 77,
        "message": {
            "message_id": 5,
            "date": int(datetime.now(UTC).timestamp()),
            "chat": {"id": uid, "type": "private"},
            "from": {"id": uid, "is_bot": False, "first_name": "Ann", "language_code": "en"},
            "text": text,
        },
    }


def _client(harness: BotHarness) -> TestClient[web.Request, web.Application]:
    app = build_webhook_app(harness.dp, harness.bot, SECRET, handle_in_background=False)
    return TestClient(TestServer(app, host="127.0.0.1"))


async def test_valid_secret_dispatches_to_the_real_dispatcher(harness: BotHarness) -> None:
    await make_user(harness.db)
    async with _client(harness) as client:
        response = await client.post("/tg/webhook", json=_update("/help"), headers={HEADER: SECRET})
        assert response.status == 200
    sent = harness.sent()
    assert sent, "the /help handler should have replied"
    assert sent[-1].chat_id == ALLOWED_ID


@pytest.mark.parametrize("headers", [{}, {HEADER: "wrong"}, {HEADER: SECRET + "x"}])
async def test_wrong_or_missing_secret_is_rejected(
    harness: BotHarness, headers: dict[str, str]
) -> None:
    await make_user(harness.db)
    async with _client(harness) as client:
        response = await client.post("/tg/webhook", json=_update("/help"), headers=headers)
        assert response.status in (401, 403)
    assert harness.session.requests == []


async def test_healthz(harness: BotHarness) -> None:
    async with _client(harness) as client:
        response = await client.get("/tg/healthz")
        assert response.status == 200
        assert await response.json() == {"status": "ok"}


def test_empty_secret_refuses_to_build() -> None:
    bot = Bot(TEST_TOKEN, session=RecordingSession())
    with pytest.raises(ValueError, match="secret"):
        build_webhook_app(build_dispatcher(), bot, "")


async def test_startup_registers_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("WEBHOOK_BASE_URL", "https://hook.example.com")
    settings = Settings()
    recording = RecordingSession()
    bot = Bot(TEST_TOKEN, session=recording)
    dp = build_dispatcher()
    await register_webhook(bot, dp, settings)

    [set_webhook] = [r for r in recording.requests if isinstance(r, SetWebhook)]
    assert set_webhook.url == "https://hook.example.com/tg/webhook"
    assert set_webhook.secret_token == SECRET
    assert set_webhook.allowed_updates == dp.resolve_used_update_types()
    assert set_webhook.drop_pending_updates is False
    assert any(isinstance(r, SetMyCommands) for r in recording.requests)
    assert any(isinstance(r, SetChatMenuButton) for r in recording.requests)
    assert not any(isinstance(r, DeleteWebhook) for r in recording.requests)


async def test_polling_deletes_webhook_first(monkeypatch: pytest.MonkeyPatch) -> None:
    recording = RecordingSession()
    bot = Bot(TEST_TOKEN, session=recording)
    dp = build_dispatcher()
    seen: list[Any] = []

    async def fake_start_polling(*bots: Bot, **kwargs: Any) -> None:
        seen.append(list(recording.requests))
        seen.append(kwargs)

    monkeypatch.setattr(dp, "start_polling", fake_start_polling)
    await run_polling(bot, dp)

    requests_before_polling, kwargs = seen
    first = requests_before_polling[0]
    assert isinstance(first, DeleteWebhook)
    assert first.drop_pending_updates is False
    assert kwargs["allowed_updates"] == dp.resolve_used_update_types()
