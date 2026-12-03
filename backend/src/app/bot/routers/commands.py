"""Slash commands. Thin: each calls `domain/` or `coach/` and sends the replies."""

from __future__ import annotations

from aiogram import Bot, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.services.me import garmin_status, user_today
from app.bot.send import send_replies
from app.coach import service as coach
from app.db.models import Credential, JobKind, Provider, User
from app.domain import onboarding
from app.domain.replies import Reply, mini_app_button, with_rows
from app.i18n import t
from app.jobs import queue
from app.notify.base import Button

LANGUAGE_CALLBACK_PREFIX = "lang:"


async def _send(bot: Bot, message: Message, replies: list[Reply]) -> None:
    await send_replies(bot, message.chat.id, replies)


async def cmd_start(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    await _send(bot, message, await onboarding.start(session, user))


async def cmd_help(message: Message, bot: Bot, lang: str) -> None:
    await _send(bot, message, [Reply(t("bot.help", lang))])


async def cmd_language(message: Message, bot: Bot, lang: str) -> None:
    buttons = [
        [
            Button(t("common.languages.en", lang), callback_data=f"{LANGUAGE_CALLBACK_PREFIX}en"),
            Button(t("common.languages.ru", lang), callback_data=f"{LANGUAGE_CALLBACK_PREFIX}ru"),
        ]
    ]
    await _send(bot, message, [Reply(t("onboarding.choose_language", lang), buttons)])


async def cmd_settings(message: Message, bot: Bot, lang: str) -> None:
    button = mini_app_button(t("bot.app.settings", lang), "settings")
    text = t("bot.settings", lang) if button else t("bot.app.missing", lang)
    await _send(bot, message, [Reply(text, with_rows(None, [button]))])


async def cmd_profile(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    await _send(bot, message, await onboarding.profile_command(session, user))


async def cmd_goal(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    await _send(bot, message, await onboarding.goal_command(session, user))


async def cmd_plan(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    await _send(bot, message, await onboarding.plan_command(session, user))


async def cmd_today(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    if onboarding.in_setup(user):
        replies = [Reply(t("bot.finish_setup", str(user.language)))]
        replies += await onboarding.resume(session, user)
    else:
        replies = [onboarding.from_coach(await coach.today_message(session, user))]
    await _send(bot, message, replies)


async def cmd_checkin(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    await _send(bot, message, await onboarding.checkin_command(session, user))


async def cmd_sync(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    lang = str(user.language)
    credential = await session.get(Credential, (user.id, Provider.GARMIN))
    if garmin_status(credential, user_today(user)) != "valid":
        button = mini_app_button(t("bot.app.connect", lang), "connect")
        await _send(
            bot, message, [Reply(t("bot.sync.not_connected", lang), with_rows(None, [button]))]
        )
        return
    await queue.enqueue_unique(session, JobKind.GARMIN_SYNC, user_id=user.id)
    await _send(bot, message, [Reply(t("bot.sync.queued", lang))])


async def cmd_clearhold(message: Message, bot: Bot, session: AsyncSession, user: User) -> None:
    if not user.training_hold:
        await _send(bot, message, [Reply(t("bot.hold.none", str(user.language)))])
        return
    await _send(bot, message, [onboarding.from_coach(await coach.clear_hold(session, user))])


def build_router() -> Router:
    router = Router(name="commands")
    router.message.register(cmd_start, CommandStart())
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_language, Command("language", "lang"))
    router.message.register(cmd_settings, Command("settings"))
    router.message.register(cmd_profile, Command("profile"))
    router.message.register(cmd_goal, Command("goal"))
    router.message.register(cmd_plan, Command("plan"))
    router.message.register(cmd_today, Command("today"))
    router.message.register(cmd_checkin, Command("checkin"))
    router.message.register(cmd_sync, Command("sync"))
    router.message.register(cmd_clearhold, Command("clearhold"))
    return router
