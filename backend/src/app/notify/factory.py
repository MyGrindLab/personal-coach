"""The only place a production `Notifier` is constructed (tests override it)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from aiogram import Bot

from app.config import get_settings
from app.notify.base import Notifier
from app.notify.fake import FakeNotifier
from app.notify.telegram import TelegramNotifier

_override: Notifier | None = None
_e2e_notifier: FakeNotifier | None = None


def _e2e() -> FakeNotifier:
    """APP_ENV=e2e: the E2E bot token is fake, so messages are recorded in memory instead."""
    global _e2e_notifier
    if _e2e_notifier is None:
        _e2e_notifier = FakeNotifier()
    return _e2e_notifier


def make_bot() -> Bot:
    """aiogram Bot for TELEGRAM_BOT_TOKEN. Raises RuntimeError when the token is unset."""
    settings = get_settings()
    if not settings.bot_enabled:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    return Bot(token=settings.telegram_bot_token.get_secret_value())


def get_notifier(bot: Bot | None = None) -> Notifier:
    """The override if active; in e2e a shared FakeNotifier; else a TelegramNotifier."""
    if _override is not None:
        return _override
    if get_settings().is_e2e:
        return _e2e()
    return TelegramNotifier(bot or make_bot())


@contextmanager
def override(notifier: Notifier) -> Iterator[None]:
    global _override
    previous = _override
    _override = notifier
    try:
        yield
    finally:
        _override = previous
