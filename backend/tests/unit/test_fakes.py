"""The provider seams: fakes behave as documented and factories honour overrides."""

from __future__ import annotations

from datetime import date
from typing import Any, cast

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramServerError
from aiogram.methods import SendMessage
from pydantic import BaseModel

from app.garmin import factory as garmin_factory
from app.garmin.base import ActivityPage, GarminAuthError, GarminNotFound, GarminUnavailable
from app.garmin.fake import FakeGarmin
from app.llm import factory as llm_factory
from app.llm.base import LLMAuthError, LLMNotConfigured, LLMQuotaError, Msg, Purpose
from app.llm.fake import FakeLLM
from app.notify import factory as notify_factory
from app.notify.base import Button, NotifyBlocked, NotifyError
from app.notify.fake import FakeNotifier
from app.notify.telegram import TelegramNotifier, split_text, to_markup


class Reply(BaseModel):
    reply: str
    plan_change_request: bool


# --- LLM -----------------------------------------------------------------------


async def test_fake_llm_structured_from_dict_and_records_calls() -> None:
    fake = FakeLLM().respond(Purpose.CHAT_REPLY, {"reply": "ok", "plan_change_request": False})
    messages = [Msg("system", "coach"), Msg("user", "hi")]
    result = await fake.structured(messages, Reply, purpose=Purpose.CHAT_REPLY)
    assert result == Reply(reply="ok", plan_change_request=False)
    [call] = fake.calls_for(Purpose.CHAT_REPLY)
    assert call.messages == tuple(messages)
    assert call.schema is Reply


async def test_fake_llm_queue_then_sticky_last() -> None:
    fake = FakeLLM().respond(Purpose.MORNING, "one", "two")
    assert [await fake.text([], purpose=Purpose.MORNING) for _ in range(3)] == [
        "one",
        "two",
        "two",
    ]


async def test_fake_llm_raises_queued_exception_and_missing_response() -> None:
    fake = FakeLLM().respond(Purpose.WEEKLY, LLMQuotaError("no quota"))
    with pytest.raises(LLMQuotaError):
        await fake.text([], purpose=Purpose.WEEKLY)
    with pytest.raises(LookupError):
        await fake.text([], purpose=Purpose.REVIEW)


async def test_fake_llm_validate_key() -> None:
    await FakeLLM().validate_key()
    with pytest.raises(LLMAuthError):
        await FakeLLM(key_valid=False).validate_key()


def test_llm_factory_override_receives_key_and_model() -> None:
    seen: list[tuple[str, str]] = []
    fake = FakeLLM()

    def builder(api_key: str, model: str) -> FakeLLM:
        seen.append((api_key, model))
        return fake

    with llm_factory.override(builder):
        assert llm_factory.build("sk-1") is fake
        assert llm_factory.build("sk-2", "user-model") is fake
    assert seen == [("sk-1", "test-model"), ("sk-2", "user-model")]


def test_llm_factory_requires_a_model(monkeypatch: pytest.MonkeyPatch, fake_llm: FakeLLM) -> None:
    monkeypatch.delenv("OPENAI_MODEL")
    with pytest.raises(LLMNotConfigured):
        llm_factory.build("sk-1")


def test_fake_llm_fixture_is_installed(fake_llm: FakeLLM) -> None:
    assert llm_factory.build("sk-any") is fake_llm


# --- Garmin --------------------------------------------------------------------


async def test_fake_garmin_exchange_and_data() -> None:
    day = date(2026, 12, 1)
    fake = FakeGarmin(valid_keys={"good"}, sleep={day: {"sleepTimeSeconds": 27000}})
    token = await fake.exchange_token("good")
    assert token.bearer
    assert token.expires_at.tzinfo is not None
    with pytest.raises(GarminAuthError):
        await fake.exchange_token("bad")
    assert await fake.daily_sleep(day) == {"sleepTimeSeconds": 27000}
    assert await fake.hrv(day) is None
    assert fake.called("daily_sleep") == [(day,)]
    # the key is never recorded
    assert all("good" not in map(str, args) for _, args in fake.calls)


async def test_fake_garmin_pages_errors_and_missing() -> None:
    fake = FakeGarmin(
        activity_pages=[ActivityPage([{"activityId": 1}], next_cursor="1"), ActivityPage()],
        errors={"stress": GarminUnavailable("503")},
    )
    first = await fake.activities()
    assert first.items == [{"activityId": 1}]
    second = await fake.activities(cursor=first.next_cursor)
    assert second.items == []
    with pytest.raises(GarminUnavailable):
        await fake.stress(date(2026, 1, 1), date(2026, 1, 2))
    with pytest.raises(GarminNotFound):
        await fake.activity_fit("404")


def test_garmin_factory_override(fake_garmin: FakeGarmin) -> None:
    assert garmin_factory.build("key") is fake_garmin


# --- notify --------------------------------------------------------------------


def test_button_validation() -> None:
    Button("ok", callback_data="ex:back_squat")
    with pytest.raises(ValueError, match="exactly one"):
        Button("bad")
    with pytest.raises(ValueError, match="exactly one"):
        Button("bad", callback_data="x", url="https://x.test")
    with pytest.raises(ValueError, match="64-byte"):
        Button("bad", callback_data="ex:" + "я" * 40)


async def test_fake_notifier_fixture(fake_notifier: FakeNotifier) -> None:
    notifier = notify_factory.get_notifier()
    await notifier.send_text(1, "hello", buttons=[[Button("Go", url="https://x.test")]])
    assert [m.text for m in fake_notifier.to(1)] == ["hello"]


def test_split_text() -> None:
    assert split_text("short") == ["short"]
    assert split_text("") == [""]
    long_text = "\n\n".join(["a" * 3000, "b" * 3000])
    assert split_text(long_text) == ["a" * 3000, "b" * 3000]
    assert all(len(chunk) <= 4096 for chunk in split_text("x" * 10000))


def test_to_markup() -> None:
    markup = to_markup(
        [[Button("cb", callback_data="ex:a"), Button("web", web_app_url="https://app.test")]]
    )
    assert markup is not None
    first, second = markup.inline_keyboard[0]
    assert first.callback_data == "ex:a"
    assert second.web_app is not None
    assert second.web_app.url == "https://app.test"
    assert to_markup(None) is None


class _StubBot:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.sent: list[dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append(kwargs)


async def test_telegram_notifier_sends_chunks_with_buttons_on_last() -> None:
    bot = _StubBot()
    notifier = TelegramNotifier(cast(Bot, bot))
    await notifier.send_text(
        7, "a" * 3000 + "\n\n" + "b" * 3000, buttons=[[Button("x", callback_data="y")]]
    )
    assert [call["reply_markup"] is None for call in bot.sent] == [True, False]


_METHOD = SendMessage(chat_id=1, text="x")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TelegramForbiddenError(_METHOD, "bot was blocked by the user"), NotifyBlocked),
        (TelegramBadRequest(_METHOD, "Bad Request: chat not found"), NotifyBlocked),
        (TelegramBadRequest(_METHOD, "Bad Request: message is too long"), NotifyError),
        (TelegramServerError(_METHOD, "Internal Server Error"), NotifyError),
    ],
)
async def test_telegram_notifier_maps_errors(error: Exception, expected: type[Exception]) -> None:
    notifier = TelegramNotifier(cast(Bot, _StubBot(error)))
    with pytest.raises(expected):
        await notifier.send_text(1, "hi")
