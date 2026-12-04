"""Sending `Reply` objects from handlers (long texts are split; buttons on the last chunk)."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from app.domain.replies import Reply
from app.logging import get_logger
from app.notify.base import NotifyError
from app.notify.telegram import TelegramNotifier, to_markup

log = get_logger(__name__)


async def send_replies(
    bot: Bot, chat_id: int, replies: Sequence[Reply], *, callback: CallbackQuery | None = None
) -> None:
    notifier = TelegramNotifier(bot)
    for reply in replies:
        if reply.edit:
            await _edit_markup(callback, reply)
            continue
        if not reply.text:
            continue
        try:
            await notifier.send_text(chat_id, reply.text, buttons=reply.buttons)
        except NotifyError as exc:
            log.warning("bot.send_failed", error=type(exc).__name__)
            return


async def _edit_markup(callback: CallbackQuery | None, reply: Reply) -> None:
    if callback is None or not isinstance(callback.message, Message):
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=to_markup(reply.buttons))
    except TelegramBadRequest as exc:  # "message is not modified" and friends
        log.info("bot.edit_failed", error=exc.message[:100])
