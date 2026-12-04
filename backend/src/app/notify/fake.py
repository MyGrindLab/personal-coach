"""`FakeNotifier`: records outgoing messages. Used by tests and APP_ENV=e2e."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.notify.base import Keyboard


@dataclass(frozen=True, slots=True)
class SentMessage:
    chat_id: int
    text: str
    buttons: Keyboard | None


@dataclass
class FakeNotifier:
    sent: list[SentMessage] = field(default_factory=list)
    # chat ids for which send_text raises (e.g. NotifyBlocked)
    errors: dict[int, BaseException] = field(default_factory=dict)

    async def send_text(
        self,
        chat_id: int,
        text: str,
        *,
        buttons: Keyboard | None = None,
    ) -> None:
        error = self.errors.get(chat_id)
        if error is not None:
            raise error
        self.sent.append(SentMessage(chat_id, text, buttons))

    def to(self, chat_id: int) -> list[SentMessage]:
        return [message for message in self.sent if message.chat_id == chat_id]
