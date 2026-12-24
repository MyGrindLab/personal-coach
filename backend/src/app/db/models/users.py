"""Users and the invite allowlist."""

from __future__ import annotations

import enum
from datetime import datetime, time

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, Text, Time, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at_column, str_enum


class Language(enum.StrEnum):
    EN = "en"
    RU = "ru"


class OnboardingState(enum.StrEnum):
    """Chat-first onboarding (design 5.1).

    `new`: no valid OpenAI key yet · `chatting`: key connected, no accepted plan ·
    `active`: a plan was accepted (scheduled morning/weekly messages start).
    """

    NEW = "new"
    CHATTING = "chatting"
    ACTIVE = "active"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    first_name: Mapped[str | None] = mapped_column(String(255))
    language: Mapped[Language] = mapped_column(
        str_enum(Language, "language", length=2),
        nullable=False,
        server_default=Language.EN.value,
    )
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, server_default="UTC")
    morning_time: Mapped[time] = mapped_column(
        Time, nullable=False, server_default=text("'07:00:00'")
    )
    weekly_summary_time: Mapped[time] = mapped_column(
        Time, nullable=False, server_default=text("'19:00:00'")
    )
    weekly_summary_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    onboarding_state: Mapped[OnboardingState] = mapped_column(
        str_enum(OnboardingState, "onboarding_state", length=16),
        nullable=False,
        server_default=OnboardingState.NEW.value,
    )
    onboarding_step: Mapped[str | None] = mapped_column(String(64))
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    training_hold: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # Rule ids / a short code only, never user text.
    training_hold_reason: Mapped[str | None] = mapped_column(Text)
    # Set when Telegram reports the user blocked the bot; scheduled messages stop until
    # the user writes to the bot again (cleared by the bot's user middleware).
    bot_blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()


class Allowlist(Base):
    """Invited users. IDs from ALLOWED_TELEGRAM_IDS / ADMIN_TELEGRAM_IDS need no row."""

    __tablename__ = "allowlist"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # null = added from env / by the system
    invited_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_column()
