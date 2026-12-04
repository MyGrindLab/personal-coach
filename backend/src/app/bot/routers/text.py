"""Free text → `domain.onboarding.on_text` (a pending /profile edit, /checkin, /goal or plan
change answer; otherwise the coach chat, which runs the red-flag guard first). Without a
valid OpenAI key the user gets a "connect your key" reply. Unknown commands and other
content get a short hint."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.types import Message
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.send import send_replies
from app.db.models import User
from app.domain import onboarding
from app.domain.replies import Reply
from app.i18n import t


async def on_text(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        replies = await onboarding.on_text(session, user, message.text or "")
    await send_replies(bot, message.chat.id, replies)


async def on_unknown_command(message: Message, bot: Bot, lang: str) -> None:
    await send_replies(bot, message.chat.id, [Reply(t("common.unknown_command", lang))])


async def on_other(message: Message, bot: Bot, lang: str) -> None:
    await send_replies(bot, message.chat.id, [Reply(t("bot.only_text", lang))])


def build_router() -> Router:
    router = Router(name="text")
    router.message.register(on_unknown_command, F.text.startswith("/"))
    router.message.register(on_text, F.text)
    router.message.register(on_other)
    return router
