from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings


def test_comma_separated_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", " 5, 6 ")
    monkeypatch.setenv("ALLOWED_TELEGRAM_IDS", "7")
    settings = Settings()
    assert settings.admin_telegram_ids == [5, 6]
    assert settings.allowed_telegram_ids == [7]
    assert settings.is_env_allowed(5)
    assert settings.is_env_allowed(7)
    assert not settings.is_env_allowed(8)
    assert settings.is_env_admin(6)
    assert not settings.is_env_admin(7)


def test_placeholders_from_env_example_are_treated_as_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ADMIN_TELEGRAM_IDS", "<comma-separated ids>")
    monkeypatch.setenv("ALLOWED_TELEGRAM_IDS", "")
    monkeypatch.setenv("OPENAI_MODEL", "<model id with structured outputs + vision>")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "<from BotFather>")
    settings = Settings()
    assert settings.admin_telegram_ids == []
    assert settings.allowed_telegram_ids == []
    assert settings.openai_model is None
    assert not settings.bot_enabled


def test_defaults_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MAX_UPLOAD_MB", "INITDATA_MAX_AGE_S", "GARMIN_SYNC_INTERVAL_MIN"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings()
    assert settings.max_upload_bytes == 200 * 1024 * 1024
    assert settings.initdata_max_age_s == 86400
    assert settings.garmin_sync_interval_min == 90


def test_secrets_are_not_in_repr() -> None:
    settings = get_settings()
    assert "TEST-TOKEN" not in repr(settings)
    assert settings.encryption_key_list[0] not in repr(settings)


# --- bot mode / webhook ---------------------------------------------------------------


def test_webhook_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BOT_MODE", "TELEGRAM_WEBHOOK_SECRET", "WEBHOOK_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings()
    assert settings.bot_mode == "webhook"
    assert settings.telegram_webhook_secret.get_secret_value() == ""
    # Falls back to MINI_APP_URL (https://mini-app.test in the test env).
    assert settings.webhook_url == "https://mini-app.test/tg/webhook"
    assert settings.webhook_config_error == "TELEGRAM_WEBHOOK_SECRET is not set"


@pytest.mark.parametrize("value", ["a", "Abc_123-xyz", "x" * 256])
def test_valid_webhook_secret(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", value)
    assert Settings().telegram_webhook_secret.get_secret_value() == value


@pytest.mark.parametrize("value", ["has space", "semi;colon", "dot.ted", "x" * 257, "ünï"])
def test_invalid_webhook_secret_is_rejected_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", value)
    with pytest.raises(ValidationError) as exc_info:
        Settings()
    assert "TELEGRAM_WEBHOOK_SECRET" in str(exc_info.value)
    assert value not in str(exc_info.value)


@pytest.mark.parametrize("value", ["<random 1-256 chars of A-Za-z0-9_->", "", "  "])
def test_webhook_placeholders_count_as_unset(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", value)
    monkeypatch.setenv("WEBHOOK_BASE_URL", "<https public origin>")
    monkeypatch.setenv("BOT_MODE", "<webhook|polling>")
    settings = Settings()
    assert settings.telegram_webhook_secret.get_secret_value() == ""
    assert settings.webhook_base_url == ""
    assert settings.bot_mode == "webhook"


def test_webhook_base_url_overrides_mini_app_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEBHOOK_BASE_URL", "https://hook.example.com/")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s3cret_value")
    settings = Settings()
    assert settings.webhook_url == "https://hook.example.com/tg/webhook"
    assert settings.webhook_config_error is None
    assert "s3cret_value" in settings.logged_secrets
    assert "s3cret_value" not in repr(settings)


def test_webhook_requires_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s3cret_value")
    monkeypatch.setenv("WEBHOOK_BASE_URL", "http://hook.example.com")
    error = Settings().webhook_config_error
    assert error is not None
    assert error.startswith("WEBHOOK_BASE_URL")
    monkeypatch.delenv("WEBHOOK_BASE_URL")
    monkeypatch.setenv("MINI_APP_URL", "http://localhost:5173")
    error = Settings().webhook_config_error
    assert error is not None
    assert error.startswith("MINI_APP_URL")


@pytest.mark.parametrize(("raw", "mode"), [("polling", "polling"), (" WEBHOOK ", "webhook")])
def test_bot_mode(monkeypatch: pytest.MonkeyPatch, raw: str, mode: str) -> None:
    monkeypatch.setenv("BOT_MODE", raw)
    assert Settings().bot_mode == mode


def test_unknown_bot_mode_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_MODE", "longpoll")
    with pytest.raises(ValidationError):
        Settings()
