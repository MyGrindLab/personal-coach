"""Profile, health constraints, and uploaded documents."""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.crypto import EncryptedJSON, EncryptedText
from app.db.base import Base, created_at_column, str_enum, updated_at_column


class Profile(Base):
    __tablename__ = "profiles"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # Non-sensitive fields: age, sex, height_cm, weight_kg, sports[], experience,
    # weekly_volume{hours,km}, availability{days[], minutes, preferred_time},
    # equipment[], location, skipped[]. Reassign the dict to persist changes.
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # {injuries, health_issues, medications, preferences}. Reassign to persist changes.
    health_enc: Mapped[dict[str, Any] | None] = mapped_column(EncryptedJSON)
    # Conversation bookkeeping, never shown to the user: health_asked_at, pending ("plan"),
    # garmin_suggested_at, asked{topic: iso time}. See `domain.profile` (meta helpers).
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    updated_at: Mapped[datetime] = updated_at_column()


class ConstraintKind(enum.StrEnum):
    MAX_HR_ZONE = "max_hr_zone"
    MAX_HR_BPM = "max_hr_bpm"
    MAX_RPE = "max_rpe"
    MAX_SESSION_MIN = "max_session_min"
    NO_IMPACT = "no_impact"
    AVOID_TAG = "avoid_tag"
    AVOID_EXERCISE = "avoid_exercise"
    NO_TRAINING = "no_training"


class ConstraintSource(enum.StrEnum):
    PROFILE = "profile"
    DOCUMENT = "document"
    CHAT = "chat"
    MANUAL = "manual"


class DocumentStatus(enum.StrEnum):
    QUEUED = "queued"
    DONE = "done"
    FAILED = "failed"


class Document(Base):
    """Extracted text only; the raw upload is deleted after parsing (design H5)."""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime: Mapped[str] = mapped_column(String(127), nullable=False)
    status: Mapped[DocumentStatus] = mapped_column(
        str_enum(DocumentStatus, "document_status"),
        nullable=False,
        server_default=DocumentStatus.QUEUED.value,
    )
    text_enc: Mapped[str | None] = mapped_column(EncryptedText)
    summary_enc: Mapped[str | None] = mapped_column(EncryptedText)
    created_at: Mapped[datetime] = created_at_column()


class HealthConstraint(Base):
    __tablename__ = "health_constraints"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[ConstraintKind] = mapped_column(
        str_enum(ConstraintKind, "constraint_kind", length=24), nullable=False
    )
    # e.g. {"zone": 2}, {"bpm": 150}, {"tag": "jumping"}, {"exercise_key": "back_squat"}
    value: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    description_enc: Mapped[str | None] = mapped_column(EncryptedText)
    source: Mapped[ConstraintSource] = mapped_column(
        str_enum(ConstraintSource, "constraint_source"), nullable=False
    )
    document_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("documents.id", ondelete="SET NULL")
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at_column()
