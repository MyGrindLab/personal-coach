"""Bot entrypoint (`python -m app.bot`): webhook (default) or long polling (`BOT_MODE`).

Webhook mode serves `POST /tg/webhook` + `GET /tg/healthz` on 0.0.0.0:8081 and registers
`<WEBHOOK_BASE_URL or MINI_APP_URL>/tg/webhook` with TELEGRAM_WEBHOOK_SECRET. The webhook is
left in place on shutdown, so updates queue at Telegram while the bot is down.

The process stays up idle (no restart loop) without TELEGRAM_BOT_TOKEN, under APP_ENV=e2e
(whose token is fake), or when webhook mode lacks an https base URL or the secret.
"""

from __future__ import annotations

import asyncio

from aiogram import Bot, Dispatcher
from aiohttp import web
from sqlalchemy import text

from app.bot.app import build_dispatcher
from app.bot.webhook import HOST, PORT, build_webhook_app, register_webhook, run_polling
from app.config import Settings, get_settings
from app.db.session import dispose_engine, get_engine
from app.logging import configure_logging, get_logger
from app.notify.factory import make_bot
from app.runtime import install_shutdown_event

log = get_logger("app.bot")


async def _idle() -> None:
    stop = install_shutdown_event()
    await stop.wait()


def _idle_reason(settings: Settings) -> str | None:
    if not settings.bot_enabled:
        return "TELEGRAM_BOT_TOKEN is not set"
    if settings.is_e2e:
        return "APP_ENV=e2e"
    if settings.bot_mode == "webhook":
        return settings.webhook_config_error
    return None


async def _run_webhook(bot: Bot, dp: Dispatcher, settings: Settings) -> None:
    app = build_webhook_app(dp, bot, settings.telegram_webhook_secret.get_secret_value())
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, HOST, PORT).start()
        stop = install_shutdown_event()
        # Register only once we're listening, so Telegram's first delivery finds us.
        await register_webhook(bot, dp, settings)
        log.info("bot.started", mode="webhook", port=PORT)
        await stop.wait()
    finally:
        await runner.cleanup()


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, secrets=settings.logged_secrets)
    reason = _idle_reason(settings)
    if reason is not None:
        # Misconfiguration is an error; the token-less/e2e cases are expected setups.
        level = log.error if settings.bot_enabled and not settings.is_e2e else log.warning
        level("bot.idle", reason=reason, bot_mode=settings.bot_mode, app_env=settings.app_env)
        await _idle()
        return
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
    bot = make_bot()
    dp = build_dispatcher()
    try:
        if settings.bot_mode == "polling":
            await run_polling(bot, dp)
        else:
            await _run_webhook(bot, dp, settings)
    finally:
        await bot.session.close()
        await dispose_engine()
        log.info("bot.stopped")


if __name__ == "__main__":
    asyncio.run(main())
