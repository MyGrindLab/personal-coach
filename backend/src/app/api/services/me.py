"""`GET /me`, `PATCH /me/settings`, `POST /me/reset`: the user plus connection statuses."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    Connections,
    GarminConnection,
    GarminStatus,
    LanguageCode,
    Me,
    MeUser,
    OpenAIConnection,
    ResetScope,
    SettingsPatch,
    format_time,
)
from app.db.models import Credential, CredentialStatus, Language, Provider, SyncState, User
from app.domain import reset as reset_domain


def user_zone(user: User) -> ZoneInfo:
    try:
        return ZoneInfo(user.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def user_today(user: User, now: dt.datetime | None = None) -> dt.date:
    """The current date in the user's time zone."""
    return (now or dt.datetime.now(dt.UTC)).astimezone(user_zone(user)).date()


def garmin_key_expiry(credential: Credential) -> dt.date | None:
    raw = credential.meta.get("key_expires_at")
    if not isinstance(raw, str):
        return None
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def garmin_status(credential: Credential | None, today: dt.date) -> GarminStatus:
    """A valid key past its `key_expires_at` date is reported as `expired`."""
    if credential is None:
        return "missing"
    if credential.status is CredentialStatus.INVALID:
        return "invalid"
    if credential.status is CredentialStatus.EXPIRED:
        return "expired"
    expires = garmin_key_expiry(credential)
    return "expired" if expires is not None and expires < today else "valid"


def _language(user: User) -> LanguageCode:
    return "ru" if user.language is Language.RU else "en"


def _openai_connection(credential: Credential | None) -> OpenAIConnection:
    if credential is None:
        return OpenAIConnection(status="missing", last4=None, model=None)
    model = credential.meta.get("model")
    # `expired` does not apply to OpenAI keys; anything not valid is reported as invalid.
    return OpenAIConnection(
        status="valid" if credential.status is CredentialStatus.VALID else "invalid",
        last4=credential.last4 or None,
        model=model if isinstance(model, str) else None,
    )


def _garmin_connection(
    credential: Credential | None, sync: SyncState | None, today: dt.date
) -> GarminConnection:
    if credential is None:
        return GarminConnection(
            status="missing",
            last4=None,
            key_expires_at=None,
            days_left=None,
            last_sync_at=sync.last_sync_at if sync else None,
            last_error=None,
        )
    expires = garmin_key_expiry(credential)
    status = garmin_status(credential, today)
    return GarminConnection(
        status=status,
        last4=credential.last4 or None,
        key_expires_at=expires,
        days_left=(expires - today).days if expires is not None else None,
        last_sync_at=sync.last_sync_at if sync else None,
        last_error=credential.last_error or (sync.last_error if sync else None),
    )


async def build_me(session: AsyncSession, user: User) -> Me:
    openai = await session.get(Credential, (user.id, Provider.OPENAI))
    garmin = await session.get(Credential, (user.id, Provider.GARMIN))
    sync = await session.get(SyncState, user.id)
    today = user_today(user)
    return Me(
        user=MeUser(
            telegram_id=user.telegram_id,
            first_name=user.first_name or "",
            language=_language(user),
            timezone=user.timezone,
            morning_time=format_time(user.morning_time),
            weekly_summary_enabled=user.weekly_summary_enabled,
            weekly_summary_time=format_time(user.weekly_summary_time),
            onboarding_state=user.onboarding_state,
            training_hold=user.training_hold,
        ),
        connections=Connections(
            openai=_openai_connection(openai),
            garmin=_garmin_connection(garmin, sync, today),
        ),
    )


async def update_settings(session: AsyncSession, user: User, patch: SettingsPatch) -> Me:
    if patch.language is not None:
        user.language = Language(patch.language)
    if patch.timezone is not None:
        user.timezone = patch.timezone
    if patch.morning_time is not None:
        user.morning_time = patch.morning_time
    if patch.weekly_summary_enabled is not None:
        user.weekly_summary_enabled = patch.weekly_summary_enabled
    if patch.weekly_summary_time is not None:
        user.weekly_summary_time = patch.weekly_summary_time
    await session.commit()
    return await build_me(session, user)


async def reset(session: AsyncSession, user: User, scope: ResetScope) -> Me | None:
    """Start over (returns the fresh `Me`) or delete everything (returns None). One
    transaction; upload files are removed after the commit."""
    if scope == "delete_all":
        result = await reset_domain.delete_user_data(session, user)
        await session.commit()
        reset_domain.remove_files(result)
        return None
    result = await reset_domain.start_over(session, user)
    await session.commit()
    reset_domain.remove_files(result)
    return await build_me(session, user)
