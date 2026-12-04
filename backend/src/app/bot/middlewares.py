"""Update middlewares, in order (design 5.2): DB session → allowlist → user → i18n.

- `DbSessionMiddleware`: one `AsyncSession` per update; commit after the handler, rollback
  on error. Everything below runs inside it.
- `AllowlistMiddleware`: private chats only; a non-allowlisted user gets one localized
  "invite only" reply per update and nothing is stored.
- `UserMiddleware`: loads the `users` row; `/start` creates it (language from Telegram's
  `language_code`). Without a row, any other update gets "send /start". Any update
  clears `bot_blocked_at` (the user can reach the bot again, so scheduled messages resume).
  Puts `user`, `lang`, and `user_created` into the handler data.

The red-flag guard is not a middleware: it runs inside every flow that takes free text
(chat, check-in, goal, plan change, health answers), before any LLM call, so each text is
guarded exactly once with the right `SafetySource`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from aiogram import BaseMiddleware, Bot
from aiogram.types import Chat, TelegramObject, Update
from aiogram.types import User as TgUser
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import allowlist
from app.domain import users as users_domain
from app.i18n import normalize_lang, t
from app.logging import get_logger

log = get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


class DbSessionMiddleware(BaseMiddleware):
    def __init__(self, factory: SessionFactory) -> None:
        self._factory = factory

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        async with self._factory() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
            except BaseException:
                await session.rollback()
                raise
            await session.commit()
            return result


async def _reply_plain(bot: Bot, event: TelegramObject, text: str) -> None:
    if not isinstance(event, Update):
        return
    if event.message is not None:
        await bot.send_message(event.message.chat.id, text)
    elif event.callback_query is not None:
        await bot.answer_callback_query(event.callback_query.id, text=text[:200], show_alert=True)


class AllowlistMiddleware(BaseMiddleware):
    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user: TgUser | None = data.get("event_from_user")
        chat: Chat | None = data.get("event_chat")
        if tg_user is None or tg_user.is_bot or (chat is not None and chat.type != "private"):
            return None
        session: AsyncSession = data["session"]
        if not await allowlist.is_allowed(session, tg_user.id):
            log.info("bot.not_allowed")
            text = t(
                "common.invite_only", normalize_lang(tg_user.language_code), telegram_id=tg_user.id
            )
            await _reply_plain(data["bot"], event, text)
            return None
        return await handler(event, data)


def _is_start(event: TelegramObject) -> bool:
    if not isinstance(event, Update) or event.message is None or not event.message.text:
        return False
    command = event.message.text.split(maxsplit=1)[0]
    return command.split("@", 1)[0] == "/start"


class UserMiddleware(BaseMiddleware):
    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user: TgUser = data["event_from_user"]
        session: AsyncSession = data["session"]
        created = False
        if _is_start(event):
            user, created = await users_domain.get_or_create(
                session,
                tg_user.id,
                first_name=tg_user.first_name,
                language_code=tg_user.language_code,
            )
        else:
            found = await users_domain.by_telegram_id(session, tg_user.id)
            if found is None:
                lang = normalize_lang(tg_user.language_code)
                await _reply_plain(data["bot"], event, t("bot.start_first", lang))
                return None
            user = found
        if tg_user.first_name and user.first_name != tg_user.first_name[:255]:
            user.first_name = tg_user.first_name[:255]
        if user.bot_blocked_at is not None:
            user.bot_blocked_at = None  # writing to the bot again means it's unblocked
        data["user"] = user
        data["user_created"] = created
        data["lang"] = str(user.language)
        return await handler(event, data)
