"""Telegram `Notifier` on top of aiogram's `Bot`. Plain text (no parse mode)."""

from __future__ import annotations

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from app.notify.base import Button, Keyboard, NotifyBlocked, NotifyError

TELEGRAM_TEXT_LIMIT = 4096


def split_text(text: str, limit: int = TELEGRAM_TEXT_LIMIT) -> list[str]:
    """Split on paragraph/line boundaries so each chunk fits one Telegram message."""
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind("\n\n", 0, limit)
        if cut <= 0:
            cut = remaining.rfind("\n", 0, limit)
        if cut <= 0:
            cut = remaining.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining or not chunks:
        chunks.append(remaining)
    return chunks


def to_markup(buttons: Keyboard | None) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[_to_button(button) for button in row] for row in buttons]
    )


def _to_button(button: Button) -> InlineKeyboardButton:
    if button.web_app_url is not None:
        return InlineKeyboardButton(text=button.text, web_app=WebAppInfo(url=button.web_app_url))
    if button.url is not None:
        return InlineKeyboardButton(text=button.text, url=button.url)
    return InlineKeyboardButton(text=button.text, callback_data=button.callback_data)


class TelegramNotifier:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_text(
        self,
        chat_id: int,
        text: str,
        *,
        buttons: Keyboard | None = None,
    ) -> None:
        chunks = split_text(text)
        try:
            for index, chunk in enumerate(chunks):
                is_last = index == len(chunks) - 1
                await self._bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    reply_markup=to_markup(buttons) if is_last else None,
                )
        except TelegramForbiddenError as exc:
            raise NotifyBlocked(f"chat {chat_id} blocked the bot") from exc
        except TelegramBadRequest as exc:
            if "chat not found" in exc.message.lower():
                raise NotifyBlocked(f"chat {chat_id} not found") from exc
            raise NotifyError(f"telegram rejected the message: {exc.message}") from exc
        except TelegramAPIError as exc:
            raise NotifyError(f"telegram error: {exc.message}") from exc
