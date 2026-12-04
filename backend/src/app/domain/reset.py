"""`/reset` and `POST /me/reset`: start over, or delete everything about a user.

- `start_over`: forgets the coaching side (profile + meta, goals, plans and their sessions,
  check-ins, chat history, health constraints, documents, safety events, sent
  notifications, and the user's not-running coaching/document jobs + their upload files),
  clears the training hold, and sets the state to `chatting` (valid OpenAI key) or `new`.
  Keeps the `users` row and its settings, credentials, Garmin/activity data
  (`sync_state`, `daily_metrics`, `activities`, `physiology`), queued `garmin_sync` /
  `activity_import` jobs (they only produce kept data), and the allowlist.
- `delete_user_data`: deletes the `users` row; every user-owned table cascades. The
  allowlist entry stays, so the user can /start again. Upload files go too.

Both only flush (one transaction, the caller commits) and return the files to remove;
call `remove_files` AFTER the commit, so a rollback never leaves rows pointing at deleted
files. The shared `exercise_explanations` cache has no user column and is never touched.

Bot confirmation: `/reset` stores `reset:<unix ts>` in `onboarding_step` and sends buttons
`rs:s:<ts>` / `rs:d:<ts>` / `rs:x`. A confirm is accepted only if its ts matches the stored
one (not a stale message: a newer /reset or any other action replaces the step) and is at
most `CONFIRM_TTL` old.
"""

from __future__ import annotations

import contextlib
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Delete, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    Checkin,
    Document,
    Goal,
    HealthConstraint,
    Job,
    JobKind,
    JobStatus,
    Message,
    OnboardingState,
    PlanSession,
    Profile,
    SafetyEvent,
    SentNotification,
    User,
)
from app.db.models import Plan as PlanRow
from app.domain import onboarding
from app.domain import users as users_domain
from app.domain.replies import Reply
from app.i18n import t
from app.logging import get_logger
from app.notify.base import Button

log = get_logger(__name__)

CALLBACK_PREFIX = "rs:"
STEP_PREFIX = "reset:"
CONFIRM_TTL = timedelta(minutes=10)

# Tables with a `user_id` column, by what `start_over` does with the user's rows.
# `tests/integration/test_reset.py` fails if a table with `user_id` is missing here.
START_OVER_DELETES = frozenset(
    {
        "profiles",
        "goals",
        "plans",
        "plan_sessions",
        "checkins",
        "messages",
        "health_constraints",
        "documents",
        "safety_events",
        "sent_notifications",
        "jobs",  # except running jobs and queued garmin_sync / activity_import
    }
)
START_OVER_KEEPS = frozenset(
    {"users", "credentials", "sync_state", "daily_metrics", "activities", "physiology"}
)
# Jobs that only produce data start_over keeps.
KEPT_JOB_KINDS = (JobKind.GARMIN_SYNC.value, JobKind.ACTIVITY_IMPORT.value)


@dataclass
class ResetResult:
    files: list[Path] = field(default_factory=list)
    directories: list[Path] = field(default_factory=list)


def _payload_path(payload: dict[str, Any] | None) -> Path | None:
    raw = (payload or {}).get("path")
    return Path(raw) if isinstance(raw, str) and raw else None


def _inside_uploads(path: Path) -> bool:
    root = get_settings().upload_dir.resolve()
    try:
        return path.resolve().is_relative_to(root) and path.resolve() != root
    except OSError:
        return False


def remove_files(result: ResetResult) -> None:
    """Best effort, after the commit. Only paths inside UPLOAD_DIR are touched."""
    for path in result.files:
        if _inside_uploads(path):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
    for directory in result.directories:
        if _inside_uploads(directory):
            shutil.rmtree(directory, ignore_errors=True)


async def start_over(session: AsyncSession, user: User) -> ResetResult:
    """Forget the coaching side of `user` (see the module docstring). Only flushes."""
    user_id = user.id
    jobs = (
        await session.execute(
            select(Job.id, Job.payload).where(
                Job.user_id == user_id,
                Job.status != JobStatus.RUNNING,
                Job.kind.not_in(KEPT_JOB_KINDS),
            )
        )
    ).all()
    result = ResetResult(files=[p for _, payload in jobs if (p := _payload_path(payload))])
    statements: list[Delete] = [
        delete(Job).where(Job.id.in_([job_id for job_id, _ in jobs])),
        delete(PlanSession).where(PlanSession.user_id == user_id),
        delete(PlanRow).where(PlanRow.user_id == user_id),
        delete(Goal).where(Goal.user_id == user_id),
        delete(HealthConstraint).where(HealthConstraint.user_id == user_id),
        delete(Document).where(Document.user_id == user_id),
        delete(Checkin).where(Checkin.user_id == user_id),
        delete(Message).where(Message.user_id == user_id),
        delete(SafetyEvent).where(SafetyEvent.user_id == user_id),
        delete(SentNotification).where(SentNotification.user_id == user_id),
        delete(Profile).where(Profile.user_id == user_id),
    ]
    for statement in statements:
        await session.execute(statement.execution_options(synchronize_session="fetch"))
    user.training_hold = False
    user.training_hold_reason = None
    user.onboarding_step = None
    ready = await users_domain.openai_ready(session, user_id)
    user.onboarding_state = OnboardingState.CHATTING if ready else OnboardingState.NEW
    await session.flush()
    log.info("reset.start_over", user_id=user_id, files=len(result.files))
    return result


async def delete_user_data(session: AsyncSession, user: User) -> ResetResult:
    """Delete the user and (by cascade) every row they own. Only flushes."""
    user_id = user.id
    payloads = await session.scalars(select(Job.payload).where(Job.user_id == user_id))
    result = ResetResult(
        files=[p for payload in payloads if (p := _payload_path(payload))],
        directories=[get_settings().upload_dir / str(user_id)],
    )
    await session.execute(
        delete(User).where(User.id == user_id).execution_options(synchronize_session="fetch")
    )
    await session.flush()
    log.info("reset.deleted", user_id=user_id)
    return result


# --- bot confirmation -----------------------------------------------------------------------


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def prompt(user: User, *, now: datetime | None = None) -> Reply:
    """`/reset`: the confirmation with Start over / Delete all / Cancel."""
    lang = str(user.language)
    stamp = int(_now(now).timestamp())
    user.onboarding_step = f"{STEP_PREFIX}{stamp}"
    return Reply(
        t("bot.reset.confirm", lang),
        [
            [Button(t("bot.reset.start_over", lang), callback_data=f"{CALLBACK_PREFIX}s:{stamp}")],
            [Button(t("bot.reset.delete_all", lang), callback_data=f"{CALLBACK_PREFIX}d:{stamp}")],
            [Button(t("common.buttons.cancel", lang), callback_data=f"{CALLBACK_PREFIX}x")],
        ],
    )


def _confirm_valid(user: User, stamp: str, now: datetime) -> bool:
    if not stamp.isdigit() or user.onboarding_step != f"{STEP_PREFIX}{stamp}":
        return False
    age = now - datetime.fromtimestamp(int(stamp), UTC)
    return -timedelta(minutes=1) <= age <= CONFIRM_TTL  # a little clock skew is fine


@dataclass
class CallbackOutcome:
    replies: list[Reply]
    result: ResetResult | None = None


async def on_callback(
    session: AsyncSession, user: User, data: str, *, now: datetime | None = None
) -> CallbackOutcome:
    lang = str(user.language)
    action, _, stamp = data.removeprefix(CALLBACK_PREFIX).partition(":")
    if action == "x":
        if (user.onboarding_step or "").startswith(STEP_PREFIX):
            user.onboarding_step = None
        return CallbackOutcome([Reply(t("bot.cancelled", lang))])
    if action not in ("s", "d") or not _confirm_valid(user, stamp, _now(now)):
        if (user.onboarding_step or "").startswith(STEP_PREFIX):
            user.onboarding_step = None
        return CallbackOutcome([Reply(t("bot.reset.expired", lang))])
    if action == "d":
        result = await delete_user_data(session, user)
        return CallbackOutcome([Reply(t("bot.reset.deleted", lang))], result)
    result = await start_over(session, user)
    ready = user.onboarding_state is OnboardingState.CHATTING
    return CallbackOutcome([onboarding.intro_reply(user, has_key=ready)], result)
