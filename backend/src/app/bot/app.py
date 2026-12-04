"""Dispatcher assembly and bot startup settings (commands list, Mini App menu button)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    BotCommand,
    ErrorEvent,
    MenuButtonWebApp,
    WebAppInfo,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.middlewares import (
    AllowlistMiddleware,
    DbSessionMiddleware,
    SessionFactory,
    UserMiddleware,
)
from app.bot.routers import admin, callbacks, commands, files, text
from app.config import get_settings
from app.db.session import get_sessionmaker
from app.i18n import LANGS, normalize_lang, t
from app.logging import get_logger

log = get_logger(__name__)

COMMANDS = (
    "today",
    "plan",
    "checkin",
    "sync",
    "goal",
    "profile",
    "language",
    "settings",
    "clearhold",
    "reset",
    "help",
)


@asynccontextmanager
async def default_session() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


async def on_error(event: ErrorEvent, bot: Bot) -> bool:
    """Log (type only, never the text) and tell the user something went wrong."""
    log.error("bot.handler_failed", error=type(event.exception).__name__, exc_info=event.exception)
    update = event.update
    try:
        if update.message is not None:
            lang = normalize_lang(
                update.message.from_user.language_code if update.message.from_user else None
            )
            await bot.send_message(update.message.chat.id, t("errors.internal", lang))
        elif update.callback_query is not None:
            lang = normalize_lang(update.callback_query.from_user.language_code)
            await bot.send_message(update.callback_query.from_user.id, t("errors.internal", lang))
    except TelegramAPIError as exc:
        log.warning("bot.error_reply_failed", error=type(exc).__name__)
    return True


def build_dispatcher(session_factory: SessionFactory = default_session) -> Dispatcher:
    dp = Dispatcher()
    dp.update.outer_middleware(DbSessionMiddleware(session_factory))
    dp.update.outer_middleware(AllowlistMiddleware())
    dp.update.outer_middleware(UserMiddleware())
    dp.include_routers(
        commands.build_router(),
        admin.build_router(),
        callbacks.build_router(),
        files.build_router(),
        text.build_router(),
    )
    dp.errors.register(on_error)
    return dp


async def configure_bot(bot: Bot) -> None:
    """Best effort: command menu per language + the chat menu button opening the Mini App."""
    try:
        for lang in LANGS:
            await bot.set_my_commands(
                [BotCommand(command=c, description=t(f"bot.cmd.{c}", lang)) for c in COMMANDS],
                language_code=None if lang == "en" else lang,
            )
        url = get_settings().mini_app_url
        if url.startswith("https://"):
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text=t("common.open_mini_app", "en")[:64], web_app=WebAppInfo(url=url)
                )
            )
        else:
            log.warning("bot.mini_app_url_not_https", detail="menu button not set")
    except TelegramAPIError as exc:
        log.warning("bot.configure_failed", error=type(exc).__name__)
