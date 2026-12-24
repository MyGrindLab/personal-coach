"""Inline buttons: goal/plan/profile (`ob:`, `q:`, `pe:`), language (`lang:`), exercise
explanations (`ex:<exercise_key>`), the training-hold clear (`hold:clear`), and the
`/reset` confirmation (`rs:`)."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.routers.commands import LANGUAGE_CALLBACK_PREFIX
from app.bot.send import send_replies
from app.coach import render
from app.coach import service as coach
from app.db.models import Language, User
from app.domain import onboarding, reset
from app.domain.replies import Reply
from app.i18n import t

ONBOARDING_PREFIXES = ("ob:", "q:", "pe:")


async def on_flow(callback: CallbackQuery, bot: Bot, session: AsyncSession, user: User) -> None:
    await callback.answer()  # answer first: Telegram drops callbacks not answered in ~15 s
    data = callback.data or ""
    chat_id = callback.from_user.id
    if data.startswith("ob:"):
        async with ChatActionSender.typing(bot=bot, chat_id=chat_id):
            replies = await onboarding.on_callback(session, user, data)
    else:
        replies = await onboarding.on_callback(session, user, data)
    await send_replies(bot, chat_id, replies, callback=callback)


async def on_language(callback: CallbackQuery, bot: Bot, user: User) -> None:
    await callback.answer()
    code = (callback.data or "").removeprefix(LANGUAGE_CALLBACK_PREFIX)
    if code not in {lang.value for lang in Language}:
        return
    user.language = Language(code)
    await send_replies(bot, callback.from_user.id, [Reply(t("common.language_set", code))])


async def on_exercise(callback: CallbackQuery, bot: Bot, session: AsyncSession, user: User) -> None:
    await callback.answer()
    key = (callback.data or "").removeprefix(render.EXERCISE_CALLBACK_PREFIX)
    async with ChatActionSender.typing(bot=bot, chat_id=callback.from_user.id):
        message = await coach.explain_exercise(session, user, key)
    await send_replies(bot, callback.from_user.id, [onboarding.from_coach(message)])


async def on_hold_clear(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, user: User
) -> None:
    await callback.answer()
    if not user.training_hold:
        replies = [Reply(t("bot.hold.none", str(user.language)))]
    else:
        replies = [onboarding.from_coach(await coach.clear_hold(session, user))]
    await send_replies(bot, callback.from_user.id, replies)


async def on_reset(callback: CallbackQuery, bot: Bot, session: AsyncSession, user: User) -> None:
    await callback.answer()
    chat_id = callback.from_user.id
    outcome = await reset.on_callback(session, user, callback.data or "")
    if outcome.result is not None:
        await session.commit()  # one transaction; files go only once the rows are gone
        reset.remove_files(outcome.result)
    await send_replies(bot, chat_id, outcome.replies)


async def on_unknown(callback: CallbackQuery) -> None:
    await callback.answer()


def build_router() -> Router:
    router = Router(name="callbacks")
    router.callback_query.register(on_flow, F.data.startswith(ONBOARDING_PREFIXES))
    router.callback_query.register(on_language, F.data.startswith(LANGUAGE_CALLBACK_PREFIX))
    router.callback_query.register(on_exercise, F.data.startswith(render.EXERCISE_CALLBACK_PREFIX))
    router.callback_query.register(on_hold_clear, F.data == render.HOLD_CLEAR_CALLBACK)
    router.callback_query.register(on_reset, F.data.startswith(reset.CALLBACK_PREFIX))
    router.callback_query.register(on_unknown)
    return router
