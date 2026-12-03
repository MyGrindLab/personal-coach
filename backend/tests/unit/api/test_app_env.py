"""APP_ENV=e2e: provider factories return in-process fakes (no network, no real keys)."""

from __future__ import annotations

import pytest

from app import config
from app.garmin import factory as garmin_factory
from app.garmin.base import GarminAuthError, GarminUnavailable
from app.garmin.fake import FakeGarmin
from app.llm import factory as llm_factory
from app.llm.base import LLMAuthError
from app.llm.fake import FakeLLM
from app.notify import factory as notify_factory
from app.notify.fake import FakeNotifier


@pytest.fixture
def e2e(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "e2e")
    monkeypatch.delenv("OPENAI_MODEL")  # the e2e stack sets no model
    config.get_settings.cache_clear()


def test_default_env_is_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    settings = config.Settings()
    assert settings.app_env == "dev"
    assert not settings.is_e2e


@pytest.mark.parametrize("raw", ["", "<dev|e2e|prod>"])
def test_placeholder_app_env_is_dev(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("APP_ENV", raw)
    assert config.Settings().app_env == "dev"


def test_unknown_app_env_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    with pytest.raises(ValueError, match="app_env"):
        config.Settings()


@pytest.mark.usefixtures("e2e")
async def test_e2e_llm_is_fake_and_honours_invalid_keys() -> None:
    good = llm_factory.build("sk-e2e-good-key")
    assert isinstance(good, FakeLLM)
    await good.validate_key()
    with pytest.raises(LLMAuthError):
        await llm_factory.build("sk-invalid-key").validate_key()


@pytest.mark.usefixtures("e2e")
async def test_e2e_garmin_is_fake_with_magic_keys() -> None:
    client = garmin_factory.build("garmin-good-key")
    assert isinstance(client, FakeGarmin)
    assert (await client.exchange_token("garmin-good-key")).bearer
    with pytest.raises(GarminAuthError):
        await garmin_factory.build("garmin-invalid").exchange_token("garmin-invalid")
    with pytest.raises(GarminUnavailable):
        await garmin_factory.build("garmin-down").exchange_token("garmin-down")


@pytest.mark.usefixtures("e2e")
def test_e2e_notifier_is_a_shared_fake() -> None:
    notifier = notify_factory.get_notifier()
    assert isinstance(notifier, FakeNotifier)
    assert notify_factory.get_notifier() is notifier


@pytest.mark.usefixtures("e2e")
def test_override_still_wins_in_e2e(fake_llm: FakeLLM, fake_garmin: FakeGarmin) -> None:
    assert llm_factory.build("sk-anything", "m") is fake_llm
    assert garmin_factory.build("key") is fake_garmin
