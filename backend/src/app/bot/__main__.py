"""Bot entrypoint (`python -m app.bot`).

T1 stub: routers are not implemented yet (task T6). The process stays up idle and
does NOT poll Telegram, because polling without handlers would acknowledge and
drop real users' updates.
"""

from __future__ import annotations

import asyncio

from app.config import get_settings
from app.logging import configure_logging, get_logger
from app.runtime import install_shutdown_event

log = get_logger("app.bot")


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop = install_shutdown_event()
    log.info("bot.started", mode="stub", bot_enabled=settings.bot_enabled)
    await stop.wait()
    log.info("bot.stopped")


if __name__ == "__main__":
    asyncio.run(main())
