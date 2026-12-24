"""Postgres job queue: enqueue / claim (FOR UPDATE SKIP LOCKED) / complete / fail.

Callers own the transaction: every function only flushes. The consumer pattern is

    async with session_scope() as s:           # tx 1: claim
        job = await claim(s)
    ... run the handler ...
    async with session_scope() as s:           # tx 2: record the outcome
        await complete(s, job_id)  /  await fail(s, job_id, error)
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, JobStatus

MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 30
BACKOFF_MAX_S = 60 * 60
STALE_RUNNING_AFTER = timedelta(minutes=30)
_ERROR_MAX_LEN = 2000


def backoff_delay(attempts: int) -> timedelta:
    """Exponential: 30 s, 60 s, 120 s, ... capped at 1 h. `attempts` counts tries so far."""
    exponent = max(attempts - 1, 0)
    return timedelta(seconds=min(BACKOFF_BASE_S * 2**exponent, BACKOFF_MAX_S))


async def enqueue(
    session: AsyncSession,
    kind: str,
    *,
    user_id: int | None = None,
    payload: dict[str, Any] | None = None,
    run_after: datetime | None = None,
) -> Job:
    job = Job(kind=kind, user_id=user_id, payload=payload or {})
    if run_after is not None:
        job.run_after = run_after
    session.add(job)
    await session.flush()
    return job


async def enqueue_unique(
    session: AsyncSession,
    kind: str,
    *,
    user_id: int,
    payload: dict[str, Any] | None = None,
) -> Job:
    """Reuse a queued/running job of the same kind for this user (e.g. `/sync`), else enqueue."""
    existing = await session.scalar(
        select(Job)
        .where(
            Job.user_id == user_id,
            Job.kind == kind,
            Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
        )
        .order_by(Job.id)
        .limit(1)
    )
    if existing is not None:
        return existing
    return await enqueue(session, kind, user_id=user_id, payload=payload)


async def claim(session: AsyncSession, *, kinds: Collection[str] | None = None) -> Job | None:
    """Lock and mark `running` the oldest due job (or a stale `running` one after a crash)."""
    now = func.now()
    due = or_(
        (Job.status == JobStatus.QUEUED) & (Job.run_after <= now),
        (Job.status == JobStatus.RUNNING) & (Job.started_at < now - STALE_RUNNING_AFTER),
    )
    stmt = (
        select(Job)
        .where(due)
        .order_by(Job.run_after, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if kinds is not None:
        stmt = stmt.where(Job.kind.in_(list(kinds)))
    job = await session.scalar(stmt)
    if job is None:
        return None
    job.status = JobStatus.RUNNING
    job.attempts += 1
    job.started_at = datetime.now(UTC)
    await session.flush()
    return job


async def _get(session: AsyncSession, job_id: int) -> Job:
    job = await session.get(Job, job_id, with_for_update=True)
    if job is None:
        raise LookupError(f"job {job_id} not found")
    return job


async def complete(session: AsyncSession, job_id: int) -> Job:
    job = await _get(session, job_id)
    job.status = JobStatus.DONE
    job.last_error = None
    job.finished_at = datetime.now(UTC)
    await session.flush()
    return job


async def fail(
    session: AsyncSession,
    job_id: int,
    error: str,
    *,
    retry: bool = True,
    retry_after: timedelta | None = None,
) -> Job:
    """Record a failure. Re-queue with backoff unless `retry=False` or attempts are exhausted.

    `error` is stored and may be shown to the user: never put secrets or user text in it.
    """
    job = await _get(session, job_id)
    job.last_error = error[:_ERROR_MAX_LEN]
    if retry and job.attempts < MAX_ATTEMPTS:
        job.status = JobStatus.QUEUED
        job.run_after = datetime.now(UTC) + (retry_after or backoff_delay(job.attempts))
    else:
        job.status = JobStatus.FAILED
        job.finished_at = datetime.now(UTC)
    await session.flush()
    return job
