"""Scheduled-message handlers (design 6): `morning`, `weekly`, `key_expiry`,
`post_workout_review`. Enqueued by `worker.ticks.notify_tick` (the review by the Garmin
sync / file import).

Payloads (`user_id` on the job):
- `morning`, `weekly`: `{"key": "<local date YYYY-MM-DD>"}`.
- `key_expiry`: `{"key": "exp:<date>:<n>", "expires": "<YYYY-MM-DD>", "threshold": n}`.
- `post_workout_review`: `{"activity_id": int}`.

Every handler: skips users who blocked the bot or aren't eligible (`morning`, `weekly`,
`key_expiry`: state `active`; `post_workout_review`: not `new` and a valid OpenAI key); claims the
`sent_notifications` row (see `domain.notifications.claim`) before generating/sending, so a
second job for the same key is a no-op; sends inside the job's transaction. `NotifyBlocked`
marks the user and completes the job; a transient `NotifyError` rolls everything back and
retries. A training hold turns morning/weekly into the hold reminder and skips reviews.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import render, service
from app.db.models import (
    Activity,
    Credential,
    CredentialStatus,
    Job,
    JobKind,
    JobStatus,
    Provider,
    SyncState,
    User,
)
from app.domain import notifications as notif
from app.domain import users as users_domain
from app.domain.plans import service as plans_service
from app.garmin.base import GarminError
from app.garmin.sync import sync_user
from app.i18n import t
from app.jobs.handlers import JobContext, JobPermanentError, JobRetryLater, register
from app.logging import get_logger
from app.notify.base import Button, Keyboard, NotifyBlocked, NotifyError

log = get_logger(__name__)

QUICK_SYNC_AFTER = dt.timedelta(minutes=60)
LLM_RETRY_ATTEMPTS = 3
"""Review/weekly: retry a transient OpenAI outage this many times, then send the fallback."""


async def _user(session: AsyncSession, job: Job) -> User:
    if job.user_id is None:
        raise JobPermanentError("job has no user")
    user = await session.get(User, job.user_id)
    if user is None:
        raise JobPermanentError("user not found")
    return user


def _payload_date(payload: dict[str, Any]) -> dt.date:
    raw = payload.get("key")
    if not isinstance(raw, str):
        raise JobPermanentError("missing key")
    try:
        return dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise JobPermanentError("invalid key") from exc


def _skip(ctx: JobContext, user: User, kind: str, *, allowed: bool | None = None) -> bool:
    """True if nothing may be sent to this user (logged). `allowed` overrides the default
    `notif.can_notify` eligibility."""
    if ctx.notifier is None:
        log.warning("notify.disabled", user_id=user.id, kind=kind)
        return True
    if not (notif.can_notify(user) if allowed is None else allowed):
        log.info(
            "notify.skipped",
            user_id=user.id,
            kind=kind,
            state=str(user.onboarding_state),
            blocked=user.bot_blocked_at is not None,
        )
        return True
    return False


async def _deliver(
    ctx: JobContext, user: User, text: str, buttons: Keyboard | None, kind: str
) -> bool:
    """Send. NotifyBlocked → mark the user (the job still completes, the claim stays);
    any other NotifyError → retry the whole job (its claim rolls back)."""
    assert ctx.notifier is not None
    try:
        await ctx.notifier.send_text(user.telegram_id, text, buttons=buttons)
    except NotifyBlocked:
        notif.mark_blocked(user, ctx.now())
        log.warning("notify.blocked", user_id=user.id, kind=kind)
        return False
    except NotifyError as exc:
        raise JobRetryLater("telegram send failed") from exc
    log.info("notify.sent", user_id=user.id, kind=kind)
    return True


def _llm_should_retry(job: Job, reason: service.FailureReason | None) -> bool:
    return reason is service.FailureReason.UNAVAILABLE and job.attempts < LLM_RETRY_ATTEMPTS


# --- morning ----------------------------------------------------------------------------


async def _quick_sync(ctx: JobContext, session: AsyncSession, user: User) -> None:
    """Design 6: sync first if the last Garmin sync is older than 60 min. Best effort, in a
    savepoint, skipped while a `garmin_sync` job for the user is queued or running."""
    credential = await session.get(Credential, (user.id, Provider.GARMIN))
    if credential is None or credential.status is not CredentialStatus.VALID:
        return
    state = await session.get(SyncState, user.id)
    now = ctx.now()
    if state is not None and state.last_sync_at and state.last_sync_at > now - QUICK_SYNC_AFTER:
        return
    busy = await session.scalar(
        select(
            exists().where(
                Job.user_id == user.id,
                Job.kind == JobKind.GARMIN_SYNC.value,
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        )
    )
    if busy:
        return
    try:
        async with session.begin_nested():
            await sync_user(session, user.id, now=now)
    except (GarminError, SQLAlchemyError) as exc:
        log.warning("morning.quick_sync_failed", user_id=user.id, error=type(exc).__name__)


@register(JobKind.MORNING)
async def handle_morning(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    user = await _user(session, job)
    day = _payload_date(job.payload or {})
    if _skip(ctx, user, "morning"):
        return
    if notif.local_now(user, ctx.now()).date() != day:
        log.info("morning.stale", user_id=user.id)  # retried past its day: don't send
        return
    if not await notif.claim(session, user.id, notif.NotificationKind.MORNING, day.isoformat()):
        return
    if not user.training_hold:
        await _quick_sync(ctx, session, user)
    message = await service.morning_message(session, user, day=day)
    await _deliver(ctx, user, message.text, message.buttons, "morning")


# --- weekly -----------------------------------------------------------------------------


def _next_week_text(outcome: service.WeekOutcome, lang: str) -> str | None:
    if not outcome.sessions:
        return None
    bodies = [plans_service.session_body(row) for row in outcome.sessions]
    lines = [render.session_short(body, lang) for body in bodies]
    return "\n".join([t("coaching.next_week_header", lang), *lines])


@register(JobKind.WEEKLY)
async def handle_weekly(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    """Sunday: generate next week's sessions (idempotent, also with the summary off), then
    send the summary if enabled."""
    user = await _user(session, job)
    day = _payload_date(job.payload or {})
    if not notif.can_notify(user):
        log.info("notify.skipped", user_id=user.id, kind="weekly")
        return
    if not await notif.claim(session, user.id, notif.NotificationKind.WEEKLY, day.isoformat()):
        return
    lang = str(user.language)
    week = await service.plan_next_week(session, user, week_start=day + dt.timedelta(days=1))
    if _llm_should_retry(job, week.degraded_reason):
        raise JobRetryLater("openai unavailable")
    log.info(
        "weekly.planned",
        user_id=user.id,
        status=week.status.value,
        sessions=len(week.sessions),
        replaced=week.replaced,
    )
    if not user.weekly_summary_enabled:
        return
    if ctx.notifier is None:
        log.warning("notify.disabled", user_id=user.id, kind="weekly")
        return
    message = await service.weekly_message(session, user, day=day)
    if _llm_should_retry(job, message.degraded_reason):
        raise JobRetryLater("openai unavailable")
    text, buttons = message.text, message.buttons
    extra = _next_week_text(week, lang)
    if extra is not None:
        text = f"{text}\n\n{extra}"
        change = Button(t("bot.plan.change_button", lang), callback_data="ob:pc")
        buttons = [*(buttons or []), [change]]
    await _deliver(ctx, user, text, buttons, "weekly")


# --- key_expiry -------------------------------------------------------------------------


@register(JobKind.KEY_EXPIRY)
async def handle_key_expiry(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    user = await _user(session, job)
    payload = job.payload or {}
    key = payload.get("key")
    expires_raw = payload.get("expires")
    if not isinstance(key, str) or not isinstance(expires_raw, str):
        raise JobPermanentError("invalid payload")
    try:
        expires = dt.date.fromisoformat(expires_raw)
    except ValueError as exc:
        raise JobPermanentError("invalid expires") from exc
    credential = await session.get(Credential, (user.id, Provider.GARMIN))
    today = notif.local_now(user, ctx.now()).date()
    if credential is not None and notif.expire_if_past(credential, today):
        await session.flush()
        log.info("key_expiry.marked_expired", user_id=user.id)
    if _skip(ctx, user, "key_expiry"):
        return
    if (
        credential is None
        or credential.status is CredentialStatus.INVALID
        or notif.garmin_key_expiry(credential) != expires
    ):
        log.info("key_expiry.outdated", user_id=user.id)  # key removed or replaced meanwhile
        return
    if not await notif.claim(session, user.id, notif.NotificationKind.KEY_EXPIRY, key):
        return
    lang = str(user.language)
    button = notif.connect_button(lang)
    await _deliver(
        ctx,
        user,
        notif.key_expiry_text(lang, expires, today),
        [[button]] if button is not None else None,
        "key_expiry",
    )


# --- post_workout_review ----------------------------------------------------------------


def _activity_id(payload: dict[str, Any]) -> int:
    value = payload.get("activity_id")
    if isinstance(value, bool) or not isinstance(value, int):
        raise JobPermanentError("invalid activity_id")
    return value


@register(JobKind.POST_WORKOUT_REVIEW)
async def handle_post_workout_review(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    user = await _user(session, job)
    activity_id = _activity_id(job.payload or {})
    eligible = notif.can_review(user) and await users_domain.openai_ready(session, user.id)
    if _skip(ctx, user, "review", allowed=eligible):
        return
    if user.training_hold:
        log.info("review.skipped_hold", user_id=user.id)
        return
    activity = await session.get(Activity, activity_id)
    if activity is None or activity.user_id != user.id:
        raise JobPermanentError("activity not found")
    if activity.reviewed_at is not None:
        return
    if not await notif.claim(session, user.id, notif.NotificationKind.REVIEW, str(activity_id)):
        return
    message = await service.review_message(session, user, activity_id)
    if _llm_should_retry(job, message.degraded_reason):
        raise JobRetryLater("openai unavailable")
    await _deliver(ctx, user, message.text, message.buttons, "review")
