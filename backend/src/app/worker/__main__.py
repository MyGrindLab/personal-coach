"""Worker entrypoint (`python -m app.worker`).

Runs the job-queue consumer (`worker/runner.py`, handlers from the registry in
`jobs/handlers.py`) and the periodic ticks (`worker/ticks.py`, under an advisory
lock) until SIGTERM. Add job kinds via `jobs.handlers.HANDLER_MODULES` and ticks
via `worker.ticks.TICKS`; this file needs no change for either.
"""

from __future__ import annotations

import asyncio

from aiogram import Bot
from sqlalchemy import text

from app.config import get_settings
from app.db.session import dispose_engine, get_engine
from app.jobs.handlers import JobContext, load_handlers
from app.logging import configure_logging, get_logger
from app.notify.factory import get_notifier, make_bot
from app.runtime import install_shutdown_event
from app.worker.runner import Runner
from app.worker.ticks import run_ticks

log = get_logger("app.worker")


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, secrets=settings.logged_secrets)
    stop = install_shutdown_event()
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))

    bot: Bot | None = make_bot() if settings.bot_enabled else None
    if bot is None:
        log.warning("worker.no_bot_token", detail="notifications are disabled")
    ctx = JobContext(notifier=get_notifier(bot) if bot is not None else None)
    registry = load_handlers()
    runner = Runner(ctx, registry)
    log.info("worker.started", kinds=sorted(registry))
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(runner.run_forever(stop))
            group.create_task(run_ticks(stop))
    finally:
        if bot is not None:
            await bot.session.close()
        await dispose_engine()
        log.info("worker.stopped")


if __name__ == "__main__":
    asyncio.run(main())
