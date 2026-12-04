"""Files sent in chat → `activity_import` / `document` jobs (see `domain/files.py`)."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import Message
from aiohttp import ClientError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.send import send_replies
from app.db.models import User
from app.domain import files
from app.logging import get_logger

log = get_logger(__name__)


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


async def on_file(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    if message.document is not None:
        raw_name, file_id, size = (
            message.document.file_name,
            message.document.file_id,
            message.document.file_size,
        )
    elif message.photo:
        photo = message.photo[-1]  # the largest size
        raw_name, file_id, size = files.PHOTO_FILENAME, photo.file_id, photo.file_size
    else:
        return
    chat_id = message.chat.id
    incoming = files.classify(raw_name)
    if incoming is None:
        await send_replies(bot, chat_id, [files.unsupported_reply(user)])
        return
    if size is not None and size > files.max_bytes():
        await send_replies(bot, chat_id, [files.too_big_reply(user)])
        return

    path = files.target_path(user, incoming)
    await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
    try:
        await bot.download(file_id, destination=path)
    except TelegramBadRequest as exc:
        _remove(path)
        too_big = "too big" in exc.message.lower()
        log.warning("bot.download_failed", error=type(exc).__name__, too_big=too_big)
        await send_replies(
            bot, chat_id, [files.too_big_reply(user) if too_big else files.failed_reply(user)]
        )
        return
    except (TelegramAPIError, ClientError, OSError, TimeoutError) as exc:
        _remove(path)
        log.warning("bot.download_failed", error=type(exc).__name__)
        await send_replies(bot, chat_id, [files.failed_reply(user)])
        return

    real_size, sha256 = await asyncio.to_thread(files.digest, path)
    if real_size == 0 or real_size > files.max_bytes():
        _remove(path)
        reply = files.too_big_reply(user) if real_size else files.failed_reply(user)
        await send_replies(bot, chat_id, [reply])
        return
    try:
        queued = await files.enqueue(
            session, user, incoming, path, size_bytes=real_size, sha256=sha256
        )
    except BaseException:
        _remove(path)
        raise
    log.info("bot.file_queued", job_id=queued.job.id, kind=incoming.kind, deferred=queued.deferred)
    await send_replies(bot, chat_id, [files.queued_reply(user, incoming, queued)])


def build_router() -> Router:
    router = Router(name="files")
    router.message.register(on_file, F.document | F.photo)
    return router
