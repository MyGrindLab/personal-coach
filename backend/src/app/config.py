"""Application settings: the single source of environment variables.

Every env var the backend reads is declared here. Defaults are safe, non-secret
values so the test suite and `make check` run without a `.env`.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split_csv(value: Any) -> Any:
    """Accept `1,2,3` (env style) as well as a real list."""
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


def _is_placeholder(value: str) -> bool:
    """`.env.example` ships `<...>` placeholders; treat a copied placeholder as unset."""
    stripped = value.strip()
    return not stripped or (stripped.startswith("<") and stripped.endswith(">"))


IdList = Annotated[list[int], NoDecode]

AppEnv = Literal["dev", "test", "e2e", "prod"]

BotMode = Literal["webhook", "polling"]

WEBHOOK_PATH = "/tg/webhook"

# Telegram's rule for setWebhook `secret_token`.
_WEBHOOK_SECRET_RE = re.compile(r"[A-Za-z0-9_-]{1,256}")


class Settings(BaseSettings):
    # hide_input_in_errors: a rejected secret must not end up in the ValidationError text.
    model_config = SettingsConfigDict(
        env_file=None, extra="ignore", case_sensitive=False, hide_input_in_errors=True
    )

    # `e2e`: provider factories (LLM, Garmin, notifier) return in-process fakes and the
    # API provisions the `users` row itself (no bot runs in the E2E stack).
    app_env: AppEnv = "dev"

    # --- Telegram -------------------------------------------------------------
    telegram_bot_token: SecretStr = SecretStr("")
    admin_telegram_ids: IdList = Field(default_factory=list)
    allowed_telegram_ids: IdList = Field(default_factory=list)
    mini_app_url: str = ""
    mini_app_origin: str = ""
    initdata_max_age_s: int = Field(default=86400, gt=0)
    # `webhook`: the bot serves POST /tg/webhook on :8081; `polling`: long polling.
    bot_mode: BotMode = "webhook"
    telegram_webhook_secret: SecretStr = SecretStr("")
    # Public https origin Telegram posts to; empty -> MINI_APP_URL.
    webhook_base_url: str = ""

    # --- storage --------------------------------------------------------------
    database_url: str = "postgresql+asyncpg://coach:coach@postgres:5432/coach"
    # Comma-separated Fernet keys. The first one encrypts; all of them decrypt.
    encryption_keys: SecretStr = SecretStr("")
    upload_dir: Path = Path("/data/uploads")
    max_upload_mb: int = Field(default=200, gt=0)

    # --- providers ------------------------------------------------------------
    # No default model is guessed (design H1); a per-user override lives in
    # credentials.meta.model.
    openai_model: str | None = None
    garmin_api_base: str = "https://personal.connectapi.garmin.com"
    garmin_sync_interval_min: int = Field(default=90, gt=0)

    # --- ops ------------------------------------------------------------------
    log_level: str = "INFO"

    @field_validator("admin_telegram_ids", "allowed_telegram_ids", mode="before")
    @classmethod
    def _parse_ids(cls, value: Any) -> Any:
        if isinstance(value, str) and _is_placeholder(value):
            return []
        return _split_csv(value)

    @field_validator("openai_model", mode="before")
    @classmethod
    def _model_placeholder(cls, value: Any) -> Any:
        if isinstance(value, str) and _is_placeholder(value):
            return None
        return value

    @field_validator("telegram_bot_token", "encryption_keys", mode="before")
    @classmethod
    def _secret_placeholder(cls, value: Any) -> Any:
        if isinstance(value, str) and _is_placeholder(value):
            return ""
        return value

    @field_validator("telegram_webhook_secret", mode="before")
    @classmethod
    def _webhook_secret(cls, value: Any) -> Any:
        if isinstance(value, str):
            if _is_placeholder(value):
                return ""
            if not _WEBHOOK_SECRET_RE.fullmatch(value):
                raise ValueError("TELEGRAM_WEBHOOK_SECRET must be 1-256 chars of [A-Za-z0-9_-]")
        return value

    @field_validator("webhook_base_url", mode="before")
    @classmethod
    def _webhook_base(cls, value: Any) -> Any:
        if isinstance(value, str):
            return "" if _is_placeholder(value) else value.strip()
        return value

    @field_validator("bot_mode", mode="before")
    @classmethod
    def _bot_mode(cls, value: Any) -> Any:
        if isinstance(value, str):
            return "webhook" if _is_placeholder(value) else value.strip().lower()
        return value

    @field_validator("app_env", mode="before")
    @classmethod
    def _app_env(cls, value: Any) -> Any:
        if isinstance(value, str):
            return "dev" if _is_placeholder(value) else value.strip().lower()
        return value

    @field_validator("log_level")
    @classmethod
    def _upper_level(cls, value: str) -> str:
        return value.upper()

    @property
    def is_e2e(self) -> bool:
        return self.app_env == "e2e"

    @property
    def encryption_key_list(self) -> list[str]:
        raw = self.encryption_keys.get_secret_value()
        return [key.strip() for key in raw.split(",") if key.strip()]

    @property
    def logged_secrets(self) -> list[str]:
        """Process-wide secrets the log scrubber removes verbatim."""
        return [
            self.telegram_bot_token.get_secret_value(),
            self.telegram_webhook_secret.get_secret_value(),
            *self.encryption_key_list,
        ]

    @property
    def webhook_base(self) -> str:
        return (self.webhook_base_url or self.mini_app_url).strip().rstrip("/")

    @property
    def webhook_url(self) -> str:
        """`<WEBHOOK_BASE_URL or MINI_APP_URL>/tg/webhook`. Contains no secret."""
        return f"{self.webhook_base}{WEBHOOK_PATH}"

    @property
    def webhook_config_error(self) -> str | None:
        """Why webhook mode can't start (names the env var), or None when it can."""
        if not self.telegram_webhook_secret.get_secret_value():
            return "TELEGRAM_WEBHOOK_SECRET is not set"
        if not self.webhook_base.startswith("https://"):
            source = "WEBHOOK_BASE_URL" if self.webhook_base_url else "MINI_APP_URL"
            return (
                f"{source} must be an https URL (WEBHOOK_BASE_URL, defaulting to MINI_APP_URL, "
                "is where Telegram posts updates)"
            )
        return None

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def bot_enabled(self) -> bool:
        return bool(self.telegram_bot_token.get_secret_value())

    def is_env_allowed(self, telegram_id: int) -> bool:
        """IDs listed in env are allowed without an `allowlist` row."""
        return telegram_id in self.allowed_telegram_ids or telegram_id in self.admin_telegram_ids

    def is_env_admin(self, telegram_id: int) -> bool:
        return telegram_id in self.admin_telegram_ids


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests call `get_settings.cache_clear()` after changing env."""
    return Settings()
