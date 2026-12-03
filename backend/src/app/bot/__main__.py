"""Bot entrypoint (`python -m app.bot`): aiogram long polling.

Without TELEGRAM_BOT_TOKEN (or under APP_ENV=e2e, whose token is fake) the process stays
up idle and does not poll.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.bot.app import build_dispatcher, configure_bot
from app.config import get_settings
from app.db.session import dispose_engine, get_engine
from app.logging import configure_logging, get_logger
from app.notify.factory import make_bot
from app.runtime import install_shutdown_event

log = get_logger("app.bot")


async def _idle() -> None:
    stop = install_shutdown_event()
    await stop.wait()


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, secrets=settings.logged_secrets)
    if not settings.bot_enabled or settings.is_e2e:
        log.warning("bot.idle", bot_enabled=settings.bot_enabled, app_env=settings.app_env)
        await _idle()
        return
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
    bot = make_bot()
    dp = build_dispatcher()
    try:
        await configure_bot(bot)
        log.info("bot.started", mode="polling")
        # aiogram installs SIGTERM/SIGINT handlers and stops polling on them.
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()
        await dispose_engine()
        log.info("bot.stopped")


if __name__ == "__main__":
    asyncio.run(main())
