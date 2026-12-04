"""Check-ins, chat/scheduled messages, and safety events."""

from __future__ import annotations

import enum
from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.crypto import EncryptedText
from app.db.base import Base, created_at_column, str_enum


class Checkin(Base):
    __tablename__ = "checkins"
    __table_args__ = (Index("ix_checkins_user_id_local_date", "user_id", "local_date"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    text_enc: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    # {fatigue, soreness, mood, sleep_quality: 1-10 | null, pain_locations: []}
    parsed: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    red_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = created_at_column()


class MessageRole(enum.StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class MessageKind(enum.StrEnum):
    CHAT = "chat"
    MORNING = "morning"
    REVIEW = "review"
    WEEKLY = "weekly"
    ONBOARDING = "onboarding"


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_user_id_created_at", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[MessageRole] = mapped_column(str_enum(MessageRole, "message_role"), nullable=False)
    kind: Mapped[MessageKind] = mapped_column(str_enum(MessageKind, "message_kind"), nullable=False)
    content_enc: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class SafetySource(enum.StrEnum):
    CHAT = "chat"
    CHECKIN = "checkin"
    ONBOARDING = "onboarding"
    DOCUMENT = "document"


class SafetyEvent(Base):
    __tablename__ = "safety_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source: Mapped[SafetySource] = mapped_column(
        str_enum(SafetySource, "safety_source", length=16), nullable=False
    )
    # Matched rule ids only, never the user's text.
    matched: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = created_at_column()
