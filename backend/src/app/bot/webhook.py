"""Webhook mode: the aiohttp app Telegram posts updates to, and webhook (de)registration.

`POST /tg/webhook` is aiogram's `SimpleRequestHandler`; a request without the right
`X-Telegram-Bot-Api-Secret-Token` header gets 401 and never reaches the dispatcher.
`GET /tg/healthz` is a liveness probe.
"""

from __future__ import annotations

from aiogram import Bot, Dispatcher
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from app.bot.app import configure_bot
from app.config import WEBHOOK_PATH, Settings
from app.logging import get_logger

log = get_logger(__name__)

HEALTH_PATH = "/tg/healthz"
HOST = "0.0.0.0"  # all interfaces inside the container; compose decides what is exposed
PORT = 8081


async def healthz(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


def build_webhook_app(
    dp: Dispatcher, bot: Bot, secret: str, *, handle_in_background: bool = True
) -> web.Application:
    """aiohttp app serving the webhook and the health probe.

    `handle_in_background` (aiogram's default): answer Telegram at once and run the handlers
    in a task, so a slow LLM call doesn't hit Telegram's webhook timeout. Tests pass False.
    """
    if not secret:
        # aiogram accepts every request when the secret is empty; never serve like that.
        raise ValueError("webhook secret must not be empty")
    app = web.Application()
    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=secret,
        handle_in_background=handle_in_background,
    ).register(app, path=WEBHOOK_PATH)
    app.router.add_get(HEALTH_PATH, healthz)
    setup_application(app, dp, bot=bot)
    return app


async def register_webhook(bot: Bot, dp: Dispatcher, settings: Settings) -> None:
    """Commands + menu button, then point Telegram at our webhook.

    Pending updates are kept: whatever queued at Telegram while we were down is delivered.
    """
    await configure_bot(bot)
    await bot.set_webhook(
        url=settings.webhook_url,
        secret_token=settings.telegram_webhook_secret.get_secret_value(),
        allowed_updates=dp.resolve_used_update_types(),
        drop_pending_updates=False,
    )
    # The URL holds no secret; the secret itself is never logged.
    log.info("bot.webhook_set", webhook_url=settings.webhook_url)


async def run_polling(bot: Bot, dp: Dispatcher) -> None:
    """Long polling. Removes any webhook first (Telegram refuses getUpdates while one is set);
    pending updates are kept so switching modes loses nothing."""
    await bot.delete_webhook(drop_pending_updates=False)
    await configure_bot(bot)
    log.info("bot.started", mode="polling")
    # aiogram installs SIGTERM/SIGINT handlers and stops polling on them.
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
