"""Admin-only `/invite <telegram_id>`. Non-admins get the unknown-command reply."""

from __future__ import annotations

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.send import send_replies
from app.db.models import User
from app.domain import allowlist
from app.domain.replies import Reply
from app.i18n import t

MAX_TELEGRAM_ID = 2**63 - 1


async def cmd_invite(
    message: Message, bot: Bot, session: AsyncSession, user: User, command: CommandObject
) -> None:
    lang = str(user.language)
    if not allowlist.is_admin(user):
        await send_replies(bot, message.chat.id, [Reply(t("common.unknown_command", lang))])
        return
    raw = (command.args or "").strip()
    if not raw.isdigit() or not 0 < int(raw) <= MAX_TELEGRAM_ID:
        await send_replies(bot, message.chat.id, [Reply(t("bot.invite.usage", lang))])
        return
    telegram_id = int(raw)
    added = await allowlist.invite(session, telegram_id, invited_by=user)
    key = "bot.invite.done" if added else "bot.invite.already"
    await send_replies(bot, message.chat.id, [Reply(t(key, lang, telegram_id=telegram_id))])


def build_router() -> Router:
    router = Router(name="admin")
    router.message.register(cmd_invite, Command("invite"))
    return router
