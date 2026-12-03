from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.models import Job, JobKind, JobStatus, User
from app.jobs import queue


@pytest.fixture
async def user(db: AsyncSession) -> User:
    user = User(telegram_id=9001)
    db.add(user)
    await db.flush()
    return user


def test_backoff_delay_is_exponential_and_capped() -> None:
    assert queue.backoff_delay(1) == timedelta(seconds=30)
    assert queue.backoff_delay(2) == timedelta(seconds=60)
    assert queue.backoff_delay(3) == timedelta(seconds=120)
    assert queue.backoff_delay(50) == timedelta(hours=1)


async def test_enqueue_claim_complete(db: AsyncSession, user: User) -> None:
    job = await queue.enqueue(db, JobKind.GARMIN_SYNC, user_id=user.id, payload={"days": 3})
    assert job.status is JobStatus.QUEUED

    claimed = await queue.claim(db)
    assert claimed is not None
    assert claimed.id == job.id
    assert claimed.status is JobStatus.RUNNING
    assert claimed.attempts == 1
    assert claimed.started_at is not None
    assert await queue.claim(db) is None  # nothing else due

    done = await queue.complete(db, job.id)
    assert done.status is JobStatus.DONE
    assert done.finished_at is not None


async def test_claim_respects_run_after_and_kinds(db: AsyncSession, user: User) -> None:
    await queue.enqueue(
        db, JobKind.MORNING, user_id=user.id, run_after=datetime.now(UTC) + timedelta(hours=1)
    )
    doc = await queue.enqueue(db, JobKind.DOCUMENT, user_id=user.id)
    assert await queue.claim(db, kinds=[JobKind.GARMIN_SYNC]) is None
    claimed = await queue.claim(db, kinds=[JobKind.DOCUMENT, JobKind.MORNING])
    assert claimed is not None
    assert claimed.id == doc.id
    assert await queue.claim(db) is None  # morning job is not due yet


async def test_fail_retries_with_backoff_then_gives_up(db: AsyncSession, user: User) -> None:
    job = await queue.enqueue(db, JobKind.GARMIN_SYNC, user_id=user.id)
    for attempt in range(1, queue.MAX_ATTEMPTS + 1):
        job.run_after = datetime.now(UTC) - timedelta(seconds=1)  # make it due now
        await db.flush()
        claimed = await queue.claim(db)
        assert claimed is not None
        assert claimed.attempts == attempt
        failed = await queue.fail(db, job.id, "garmin 503")
        if attempt < queue.MAX_ATTEMPTS:
            assert failed.status is JobStatus.QUEUED
            assert failed.run_after > datetime.now(UTC)
        else:
            assert failed.status is JobStatus.FAILED
    assert job.last_error == "garmin 503"


async def test_fail_without_retry(db: AsyncSession, user: User) -> None:
    job = await queue.enqueue(db, JobKind.DOCUMENT, user_id=user.id)
    await queue.claim(db)
    failed = await queue.fail(db, job.id, "unsupported file", retry=False)
    assert failed.status is JobStatus.FAILED


async def test_enqueue_unique_reuses_pending_job(db: AsyncSession, user: User) -> None:
    first = await queue.enqueue_unique(db, JobKind.GARMIN_SYNC, user_id=user.id)
    second = await queue.enqueue_unique(db, JobKind.GARMIN_SYNC, user_id=user.id)
    assert first.id == second.id
    await queue.claim(db)
    assert (await queue.enqueue_unique(db, JobKind.GARMIN_SYNC, user_id=user.id)).id == first.id
    await queue.complete(db, first.id)
    third = await queue.enqueue_unique(db, JobKind.GARMIN_SYNC, user_id=user.id)
    assert third.id != first.id


@pytest.fixture
async def committed_jobs(db_engine: AsyncEngine) -> AsyncIterator[list[int]]:
    """Two committed jobs (visible to other connections); deleted afterwards."""
    async with AsyncSession(db_engine) as session, session.begin():
        jobs = [await queue.enqueue(session, "test_skip_locked") for _ in range(2)]
        ids = [job.id for job in jobs]
    try:
        yield ids
    finally:
        async with AsyncSession(db_engine) as session, session.begin():
            await session.execute(delete(Job).where(Job.id.in_(ids)))


async def test_concurrent_claims_skip_locked_rows(
    db_engine: AsyncEngine, committed_jobs: list[int]
) -> None:
    kinds = ["test_skip_locked"]
    async with AsyncSession(db_engine) as s1, AsyncSession(db_engine) as s2, s1.begin():
        first = await queue.claim(s1, kinds=kinds)
        # s1 still holds its row lock: s2 must skip it, not block or double-claim.
        async with s2.begin():
            second = await queue.claim(s2, kinds=kinds)
            assert first is not None
            assert second is not None
            assert first.id != second.id
            assert {first.id, second.id} == set(committed_jobs)
            async with AsyncSession(db_engine) as s3, s3.begin():
                assert await queue.claim(s3, kinds=kinds) is None
