"""Outbound-message seam. Domain/worker code sends through `Notifier`, never aiogram directly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Button:
    """Exactly one of `callback_data` (<= 64 bytes), `url`, or `web_app_url` is set."""

    text: str
    callback_data: str | None = None
    url: str | None = None
    web_app_url: str | None = None

    def __post_init__(self) -> None:
        targets = [self.callback_data, self.url, self.web_app_url]
        if sum(target is not None for target in targets) != 1:
            raise ValueError("Button needs exactly one of callback_data, url, web_app_url")
        if self.callback_data is not None and len(self.callback_data.encode("utf-8")) > 64:
            raise ValueError("callback_data exceeds Telegram's 64-byte limit")


Keyboard = list[list[Button]]
"""Rows of inline buttons."""


class NotifyError(Exception):
    """Sending failed for a transient reason (network, Telegram 5xx/429)."""


class NotifyBlocked(NotifyError):
    """The user blocked the bot or the chat no longer exists; don't retry."""


class Notifier(Protocol):
    async def send_text(
        self,
        chat_id: int,
        text: str,
        *,
        buttons: Keyboard | None = None,
    ) -> None: ...
