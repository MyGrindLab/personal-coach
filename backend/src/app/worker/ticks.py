"""Periodic ticks (design 6). They run only in the worker that holds the advisory lock,
so a second replica can't double-enqueue or double-send.

Add a tick by appending a `Tick` to `TICKS`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    Credential,
    CredentialStatus,
    JobKind,
    OnboardingState,
    Provider,
    SyncState,
    User,
)
from app.db.session import get_engine, session_scope
from app.domain import notifications
from app.jobs import queue
from app.logging import get_logger

log = get_logger(__name__)

TICK_LOCK_KEY = 0x636F_6163_6874  # arbitrary, constant per app ("coacht")
LOCK_RETRY_S = 30.0

TickFn = Callable[[AsyncSession, datetime], Awaitable[int]]


@dataclass(frozen=True, slots=True)
class Tick:
    name: str
    interval_s: float
    run: TickFn


async def _expire_garmin_keys(session: AsyncSession, now: datetime) -> None:
    rows = await session.execute(
        select(Credential, User)
        .join(User, User.id == Credential.user_id)
        .where(
            Credential.provider == Provider.GARMIN,
            Credential.status == CredentialStatus.VALID,
        )
    )
    expired = 0
    for credential, user in rows.tuples().all():
        if notifications.expire_if_past(credential, notifications.local_now(user, now).date()):
            log.info("garmin.key_expired", user_id=user.id)
            expired += 1
    if expired:
        await session.flush()


async def sync_tick(session: AsyncSession, now: datetime) -> int:
    """Enqueue `garmin_sync` for users with a valid Garmin key whose last sync is older
    than GARMIN_SYNC_INTERVAL_MIN. A queued/running sync for the user is reused.
    Keys past their `key_expires_at` are marked `expired` first and not synced."""
    await _expire_garmin_keys(session, now)
    cutoff = now - timedelta(minutes=get_settings().garmin_sync_interval_min)
    user_ids = await session.scalars(
        select(Credential.user_id)
        .outerjoin(SyncState, SyncState.user_id == Credential.user_id)
        .where(
            Credential.provider == Provider.GARMIN,
            Credential.status == CredentialStatus.VALID,
            or_(SyncState.last_sync_at.is_(None), SyncState.last_sync_at < cutoff),
        )
        .order_by(Credential.user_id)
    )
    count = 0
    for user_id in list(user_ids):
        await queue.enqueue_unique(session, JobKind.GARMIN_SYNC, user_id=user_id)
        count += 1
    return count


async def notify_tick(session: AsyncSession, now: datetime) -> int:
    """Enqueue due `morning` / `weekly` / `key_expiry` jobs (rules in
    `domain.notifications`) for `active` users (an accepted plan) who haven't blocked the
    bot; `chatting` users get only post-workout reviews, enqueued by the sync/import.
    One job per (user, kind, key): skipped if one was already
    enqueued (in any status) or the notification was already sent. The handlers claim the
    `sent_notifications` row too, so a duplicate job can never send twice."""
    rows = await session.execute(
        select(User, Credential)
        .outerjoin(
            Credential,
            (Credential.user_id == User.id) & (Credential.provider == Provider.GARMIN),
        )
        .where(User.onboarding_state == OnboardingState.ACTIVE, User.bot_blocked_at.is_(None))
        .order_by(User.id)
    )
    count = 0
    for user, garmin in rows.tuples().all():
        for due in notifications.due_notifications(user, garmin, now):
            if await notifications.already_sent(session, user.id, due.kind, due.key):
                continue
            if await notifications.job_exists(session, user.id, due.job_kind, due.key):
                continue
            await queue.enqueue(session, due.job_kind, user_id=user.id, payload=due.payload)
            count += 1
    return count


TICKS: list[Tick] = [Tick("sync", 10 * 60, sync_tick), Tick("notify", 5 * 60, notify_tick)]


async def _run_tick(tick: Tick, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with session_scope() as session:
                count = await tick.run(session, datetime.now(UTC))
            if count:
                log.info("tick.ran", tick=tick.name, enqueued=count)
        except Exception as exc:
            log.error("tick.failed", tick=tick.name, error=type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=tick.interval_s)


async def run_ticks(stop: asyncio.Event, ticks: list[Tick] | None = None) -> None:
    """Hold a session-level advisory lock on a dedicated connection while ticking.

    Without the lock (another replica has it) this keeps retrying; losing the
    connection releases the lock and the loop re-acquires.
    """
    selected = ticks if ticks is not None else TICKS
    while not stop.is_set():
        try:
            async with get_engine().connect() as conn:
                acquired = await conn.scalar(select(func.pg_try_advisory_lock(TICK_LOCK_KEY)))
                await conn.commit()
                if acquired:
                    log.info("ticks.lock_acquired")
                    async with asyncio.TaskGroup() as group:
                        for tick in selected:
                            group.create_task(_run_tick(tick, stop))
                    return
        except Exception as exc:
            log.error("ticks.lock_error", error=type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=LOCK_RETRY_S)
