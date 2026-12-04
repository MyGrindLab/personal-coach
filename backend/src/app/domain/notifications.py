"""Scheduled notifications (design 6): when each one is due, and send-once bookkeeping.

Due-time rules (all in the user's IANA time zone, DST-aware via `zoneinfo`):
- `morning`: on local date D once local time reaches `morning_time`, for `MORNING_GRACE`
  (a worker that was down all day doesn't send a "morning" plan at night). Key: `D`.
- `weekly`: on a local Sunday D once local time reaches `weekly_summary_time`, until the
  end of that Sunday. Enqueued even with the summary disabled: the job also generates next
  week's sessions. Key: `D`.
- `key_expiry`: Garmin `days_left` (key_expires_at - local today) crosses 7/3/1/0; sent
  from `morning_time` on, once per threshold. Key: `exp:<key_expires_at>:<threshold>`.
- `review`: per activity (enqueued by the Garmin sync / file import). Key: activity id.

A due time on a skipped local time (DST spring-forward) resolves to the same wall-clock
time with the pre-transition offset, i.e. it fires right after the gap; a repeated local
time (fall-back) fires on its first occurrence and the date key stops the second one.

Send-once: `claim()` inserts the `sent_notifications` row with ON CONFLICT DO NOTHING in the
job's own transaction BEFORE sending. A concurrent job for the same key blocks on the
primary key until the first commits, then sees the conflict and skips. A crash after the
send but before the commit can duplicate a message; it can never drop one (design 6).
"""

from __future__ import annotations

import datetime as dt
import enum
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    Credential,
    CredentialStatus,
    Job,
    JobKind,
    OnboardingState,
    SentNotification,
    User,
)
from app.i18n import t
from app.notify.base import Button

MORNING_GRACE = dt.timedelta(hours=3)
EXPIRY_THRESHOLDS: tuple[int, ...] = (7, 3, 1, 0)


class NotificationKind(enum.StrEnum):
    """`sent_notifications.kind` values."""

    MORNING = "morning"
    WEEKLY = "weekly"
    REVIEW = "review"
    KEY_EXPIRY = "key_expiry"


@dataclass(frozen=True, slots=True)
class Due:
    """A notification that should be enqueued now."""

    job_kind: JobKind
    kind: NotificationKind
    key: str
    payload: dict[str, object]


def user_zone(user: User) -> ZoneInfo:
    try:
        return ZoneInfo(user.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def local_now(user: User, now: dt.datetime) -> dt.datetime:
    return now.astimezone(user_zone(user))


def due_at(user: User, day: dt.date, at: dt.time) -> dt.datetime:
    """The aware UTC instant of local wall-clock `at` on `day` in the user's zone."""
    local = dt.datetime.combine(day, at.replace(tzinfo=None), tzinfo=user_zone(user))
    return local.astimezone(dt.UTC)


def can_notify(user: User) -> bool:
    """Plan-based messages (morning, weekly, key expiry) go only to `active` users (an
    accepted plan) who haven't blocked the bot."""
    return user.onboarding_state is OnboardingState.ACTIVE and user.bot_blocked_at is None


def can_review(user: User) -> bool:
    """Post-workout reviews need only a connected coach: any state but `new` (the handler
    also checks the OpenAI key is valid), not blocked."""
    return user.onboarding_state is not OnboardingState.NEW and user.bot_blocked_at is None


def morning_due(user: User, now: dt.datetime) -> Due | None:
    today = local_now(user, now).date()
    start = due_at(user, today, user.morning_time)
    if not start <= now < start + MORNING_GRACE:
        return None
    key = today.isoformat()
    return Due(JobKind.MORNING, NotificationKind.MORNING, key, {"key": key})


def weekly_due(user: User, now: dt.datetime) -> Due | None:
    today = local_now(user, now).date()
    if today.weekday() != 6:  # Sunday
        return None
    if now < due_at(user, today, user.weekly_summary_time):
        return None
    key = today.isoformat()
    return Due(JobKind.WEEKLY, NotificationKind.WEEKLY, key, {"key": key})


def garmin_key_expiry(credential: Credential) -> dt.date | None:
    raw = credential.meta.get("key_expires_at")
    if not isinstance(raw, str):
        return None
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def expire_if_past(credential: Credential, today: dt.date) -> bool:
    """Mark a `valid` Garmin key whose `key_expires_at` is before `today` (the user's local
    date) as `expired`. True if the status changed; the caller flushes. On the expiry day
    itself the key still works, so it stays `valid` (matches `api.services.me.garmin_status`).
    """
    if credential.status is not CredentialStatus.VALID:
        return False
    expires = garmin_key_expiry(credential)
    if expires is None or expires >= today:
        return False
    credential.status = CredentialStatus.EXPIRED
    return True


def expiry_threshold(days_left: int) -> int | None:
    """The tightest warning threshold `days_left` has reached (expired keys → 0)."""
    reached = [n for n in EXPIRY_THRESHOLDS if days_left <= n]
    return min(reached) if reached else None


def expiry_key(expires: dt.date, threshold: int) -> str:
    return f"exp:{expires.isoformat()}:{threshold}"


def key_expiry_due(user: User, credential: Credential | None, now: dt.datetime) -> Due | None:
    if credential is None or credential.status is CredentialStatus.INVALID:
        return None  # an invalid key was already reported when Garmin rejected it
    expires = garmin_key_expiry(credential)
    if expires is None:
        return None
    today = local_now(user, now).date()
    if now < due_at(user, today, user.morning_time):
        return None  # not in the middle of the night
    threshold = expiry_threshold((expires - today).days)
    if threshold is None:
        return None
    key = expiry_key(expires, threshold)
    return Due(
        JobKind.KEY_EXPIRY,
        NotificationKind.KEY_EXPIRY,
        key,
        {"key": key, "expires": expires.isoformat(), "threshold": threshold},
    )


def due_notifications(user: User, garmin: Credential | None, now: dt.datetime) -> list[Due]:
    if not can_notify(user):
        return []
    found = [morning_due(user, now), weekly_due(user, now), key_expiry_due(user, garmin, now)]
    return [due for due in found if due is not None]


# --- bookkeeping ------------------------------------------------------------------------


async def already_sent(
    session: AsyncSession, user_id: int, kind: NotificationKind, key: str
) -> bool:
    found = await session.scalar(
        select(
            exists().where(
                SentNotification.user_id == user_id,
                SentNotification.kind == kind.value,
                SentNotification.key == key,
            )
        )
    )
    return bool(found)


async def job_exists(session: AsyncSession, user_id: int, job_kind: JobKind, key: str) -> bool:
    """Any job (in any status) for this notification: one job per key, so a job that
    failed for good isn't re-enqueued every tick."""
    found = await session.scalar(
        select(
            exists().where(
                Job.user_id == user_id,
                Job.kind == job_kind.value,
                Job.payload["key"].astext == key,
            )
        )
    )
    return bool(found)


async def claim(
    session: AsyncSession,
    user_id: int,
    kind: NotificationKind,
    key: str,
    *,
    now: dt.datetime | None = None,
) -> bool:
    """Insert the send-once row. False if it's already there (sent, or being sent)."""
    stmt = (
        insert(SentNotification)
        .values(user_id=user_id, kind=kind.value, key=key, sent_at=now or dt.datetime.now(dt.UTC))
        .on_conflict_do_nothing(index_elements=["user_id", "kind", "key"])
        .returning(SentNotification.user_id)
    )
    inserted = await session.scalar(stmt)
    return inserted is not None


def mark_blocked(user: User, now: dt.datetime) -> None:
    user.bot_blocked_at = now


# --- texts ------------------------------------------------------------------------------


def connect_button(lang: str | None) -> Button | None:
    """Mini App "Connect" deep link; Telegram only accepts https Web App URLs."""
    url = get_settings().mini_app_url
    if not url.startswith("https://"):
        return None
    return Button(t("garmin.open_connect", lang), web_app_url=f"{url.rstrip('/')}/#/connect")


def key_expiry_text(lang: str, expires: dt.date, today: dt.date) -> str:
    days_left = (expires - today).days
    if days_left < 0:
        return t("garmin.key_expired", lang, date=expires.isoformat())
    if days_left == 0:
        return t("garmin.key_expires_today", lang, date=expires.isoformat())
    return t("garmin.key_expiring", lang, days=days_left, date=expires.isoformat())
