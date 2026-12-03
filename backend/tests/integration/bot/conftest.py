"""Bot test harness: the real Dispatcher (middlewares + routers) fed with fake updates.

`RecordingSession` replaces aiogram's HTTP session, so no request leaves the process: it
records every Bot API method and returns minimal valid results. The DB middleware gets a
factory yielding the test's rolled-back `db` session.
"""

from __future__ import annotations

import itertools
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageReplyMarkup,
    GetFile,
    SendMessage,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    Document,
    File,
    InlineKeyboardMarkup,
    Message,
    PhotoSize,
    Update,
)
from aiogram.types import User as TgUser
from sqlalchemy.ext.asyncio import AsyncSession

from app import config
from app.bot.app import build_dispatcher
from app.db.models import (
    Credential,
    CredentialStatus,
    Language,
    OnboardingState,
    Provider,
    User,
)
from app.domain import users as users_domain

ALLOWED_ID = 1001
OTHER_ALLOWED_ID = 1002
ADMIN_ID = 1000
STRANGER_ID = 5555
TEST_TOKEN = "123456:TEST-TOKEN-not-real"


class RecordingSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[TelegramMethod[Any]] = []
        self.file_bytes = b""
        self._ids = itertools.count(100)

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,  # noqa: ASYNC109 (aiogram's signature)
    ) -> Any:
        self.requests.append(method)
        if isinstance(method, SendMessage):
            return Message(
                message_id=next(self._ids),
                date=datetime.now(UTC),
                chat=Chat(id=int(method.chat_id), type="private"),
                text=method.text,
            )
        if isinstance(method, GetFile):
            return File(file_id=method.file_id, file_unique_id="u1", file_path="documents/f")
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109 (aiogram's signature)
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        yield self.file_bytes

    async def close(self) -> None:
        return None


@dataclass
class BotHarness:
    dp: Dispatcher
    bot: Bot
    session: RecordingSession
    db: AsyncSession
    _update_ids: Iterator[int] = field(default_factory=lambda: itertools.count(1))

    # --- feeding ---------------------------------------------------------------------

    def _tg_user(self, uid: int, lang: str | None) -> TgUser:
        return TgUser(id=uid, is_bot=False, first_name="Ann", language_code=lang)

    def _message(self, uid: int, lang: str | None, **kwargs: Any) -> Message:
        return Message(
            message_id=next(self._update_ids),
            date=datetime.now(UTC),
            chat=Chat(id=uid, type="private"),
            from_user=self._tg_user(uid, lang),
            **kwargs,
        )

    async def send(self, text: str, *, uid: int = ALLOWED_ID, lang: str | None = "en") -> None:
        message = self._message(uid, lang, text=text)
        await self.dp.feed_update(
            self.bot, Update(update_id=next(self._update_ids), message=message)
        )

    async def send_document(
        self,
        filename: str,
        data: bytes = b"content",
        *,
        size: int | None = None,
        uid: int = ALLOWED_ID,
    ) -> None:
        self.session.file_bytes = data
        document = Document(
            file_id="file-1",
            file_unique_id="uniq-1",
            file_name=filename,
            file_size=len(data) if size is None else size,
        )
        message = self._message(uid, "en", document=document)
        await self.dp.feed_update(
            self.bot, Update(update_id=next(self._update_ids), message=message)
        )

    async def send_photo(self, data: bytes = b"\xff\xd8jpeg", *, uid: int = ALLOWED_ID) -> None:
        self.session.file_bytes = data
        photo = [
            PhotoSize(file_id="small", file_unique_id="s", width=90, height=90, file_size=10),
            PhotoSize(
                file_id="big", file_unique_id="b", width=900, height=900, file_size=len(data)
            ),
        ]
        message = self._message(uid, "en", photo=photo)
        await self.dp.feed_update(
            self.bot, Update(update_id=next(self._update_ids), message=message)
        )

    async def press(self, data: str, *, uid: int = ALLOWED_ID) -> None:
        callback = CallbackQuery(
            id=str(next(self._update_ids)),
            from_user=self._tg_user(uid, "en"),
            chat_instance="ci",
            data=data,
            message=self._message(uid, "en", text="(question)"),
        )
        await self.dp.feed_update(
            self.bot, Update(update_id=next(self._update_ids), callback_query=callback)
        )

    # --- inspection ------------------------------------------------------------------

    def sent(self) -> list[SendMessage]:
        return [r for r in self.session.requests if isinstance(r, SendMessage)]

    def texts(self) -> list[str]:
        return [m.text for m in self.sent()]

    def last_text(self) -> str:
        return self.texts()[-1]

    def buttons(self, message: SendMessage | None = None) -> list[Any]:
        """Flattened buttons of `message` (default: the last sent message)."""
        target = message or self.sent()[-1]
        markup = target.reply_markup
        if not isinstance(markup, InlineKeyboardMarkup):
            return []
        return [b for row in markup.inline_keyboard for b in row]

    def callbacks(self, message: SendMessage | None = None) -> list[str]:
        return [b.callback_data for b in self.buttons(message) if b.callback_data]

    def all_callbacks(self) -> list[str]:
        return [c for m in self.sent() for c in self.callbacks(m)]

    def edits(self) -> list[EditMessageReplyMarkup]:
        return [r for r in self.session.requests if isinstance(r, EditMessageReplyMarkup)]

    def answered_callbacks(self) -> list[AnswerCallbackQuery]:
        return [r for r in self.session.requests if isinstance(r, AnswerCallbackQuery)]

    def clear(self) -> None:
        self.session.requests.clear()

    async def user(self, uid: int = ALLOWED_ID) -> User:
        user = await users_domain.by_telegram_id(self.db, uid)
        assert user is not None
        await self.db.refresh(user)
        return user


@pytest.fixture
def upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "uploads"
    target.mkdir()
    monkeypatch.setenv("UPLOAD_DIR", str(target))
    config.get_settings.cache_clear()
    return target


@pytest.fixture
async def harness(db: AsyncSession, upload_dir: Path) -> BotHarness:
    @asynccontextmanager
    async def factory() -> AsyncIterator[AsyncSession]:
        yield db

    recording = RecordingSession()
    bot = Bot(TEST_TOKEN, session=recording)
    return BotHarness(dp=build_dispatcher(factory), bot=bot, session=recording, db=db)


async def make_user(
    db: AsyncSession,
    *,
    telegram_id: int = ALLOWED_ID,
    state: OnboardingState = OnboardingState.ACTIVE,
    step: str | None = None,
    lang: Language = Language.EN,
    openai: bool = True,
) -> User:
    user = User(
        telegram_id=telegram_id,
        first_name="Ann",
        language=lang,
        timezone="UTC",
        onboarding_state=state,
        onboarding_step=step,
    )
    db.add(user)
    await db.flush()
    if openai:
        await add_credential(db, user, Provider.OPENAI)
    return user


async def add_credential(
    db: AsyncSession, user: User, provider: Provider, meta: dict[str, Any] | None = None
) -> Credential:
    credential = Credential(
        user_id=user.id,
        provider=provider,
        secret_enc="sk-test-0000",
        last4="0000",
        status=CredentialStatus.VALID,
        meta=meta or {},
    )
    db.add(credential)
    await db.flush()
    return credential
