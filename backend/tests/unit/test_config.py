from __future__ import annotations

import pytest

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
