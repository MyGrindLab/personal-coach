"""Per-user provider credentials (encrypted) and Garmin sync bookkeeping."""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, ForeignKey, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.crypto import EncryptedText
from app.db.base import Base, str_enum, updated_at_column


class Provider(enum.StrEnum):
    OPENAI = "openai"
    GARMIN = "garmin"


class CredentialStatus(enum.StrEnum):
    VALID = "valid"
    INVALID = "invalid"
    EXPIRED = "expired"


class Credential(Base):
    __tablename__ = "credentials"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[Provider] = mapped_column(str_enum(Provider, "provider"), primary_key=True)
    secret_enc: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    last4: Mapped[str] = mapped_column(String(4), nullable=False)
    status: Mapped[CredentialStatus] = mapped_column(
        str_enum(CredentialStatus, "credential_status"),
        nullable=False,
        server_default=CredentialStatus.VALID.value,
    )
    # openai: {"model": str}; garmin: {"key_expires_at": "YYYY-MM-DD"}. Reassign to persist.
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    bearer_enc: Mapped[str | None] = mapped_column(EncryptedText)
    bearer_expires_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = updated_at_column()


class SyncState(Base):
    __tablename__ = "sync_state"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    last_sync_at: Mapped[datetime | None]
    last_success_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    backfill_done: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    activities_cursor: Mapped[str | None] = mapped_column(Text)
