"""Worker runner + `activity_import` handler + sync tick, on the app's own engine.

These commit for real (the runner opens its own sessions), so every test deletes
its user (cascading to jobs/activities/credentials) afterwards.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine

import app.jobs.garmin_jobs  # noqa: F401  (registers the handlers under test)
from app import config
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
from app.db.session import session_scope
from app.garmin.fake import FakeGarmin
from app.jobs import queue
from app.jobs.handlers import REGISTRY, JobContext, JobSpec
from app.notify.fake import FakeNotifier
from app.worker.runner import Runner, classify
from app.worker.ticks import sync_tick
from tests.fitgen import build_fit

TELEGRAM_ID = 77_001


@pytest.fixture
def upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    return tmp_path


@pytest.fixture
async def user_id(app_engine: AsyncEngine) -> AsyncIterator[int]:
    async with session_scope() as session:
        user = User(telegram_id=TELEGRAM_ID, timezone="UTC")
        session.add(user)
        await session.flush()
        uid = user.id
    try:
        yield uid
    finally:
        async with session_scope() as session:
            await session.execute(delete(User).where(User.id == uid))


def only(kind: str) -> dict[str, JobSpec]:
    return {kind: REGISTRY[kind]}


async def enqueue(kind: str, user_id: int, payload: dict[str, object]) -> int:
    async with session_scope() as session:
        return (await queue.enqueue(session, kind, user_id=user_id, payload=payload)).id


async def get_job(job_id: int) -> Job:
    async with session_scope() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        return job


async def test_activity_import_job_stores_notifies_and_deletes_file(
    user_id: int, upload_dir: Path
) -> None:
    now = datetime.now(UTC)
    path = upload_dir / "u1.fit"
    path.write_bytes(build_fit(now - timedelta(hours=3)))
    notifier = FakeNotifier()
    runner = Runner(JobContext(notifier=notifier), only(JobKind.ACTIVITY_IMPORT))
    job_id = await enqueue(
        JobKind.ACTIVITY_IMPORT, user_id, {"path": str(path), "filename": "run.fit"}
    )

    assert await runner.run_once() == job_id
    assert (await get_job(job_id)).status is JobStatus.DONE
    assert not path.exists()
    assert len(notifier.to(TELEGRAM_ID)) == 1
    async with session_scope() as session:
        stored = list(await session.scalars(select(Activity).where(Activity.user_id == user_id)))
        reviews = list(
            await session.scalars(
                select(Job).where(Job.user_id == user_id, Job.kind == JobKind.POST_WORKOUT_REVIEW)
            )
        )
    assert len(stored) == 1
    assert [r.payload for r in reviews] == [{"activity_id": stored[0].id}]
    assert await runner.run_once() is None  # review kind isn't in this runner's registry


async def test_bad_file_fails_permanently_notifies_and_deletes(
    user_id: int, upload_dir: Path
) -> None:
    path = upload_dir / "u2.fit"
    path.write_bytes(b"not a fit")
    notifier = FakeNotifier()
    runner = Runner(JobContext(notifier=notifier), only(JobKind.ACTIVITY_IMPORT))
    job_id = await enqueue(
        JobKind.ACTIVITY_IMPORT, user_id, {"path": str(path), "filename": "x.fit"}
    )
    await runner.run_once()
    job = await get_job(job_id)
    assert job.status is JobStatus.FAILED
    assert job.attempts == 1
    assert job.last_error is not None
    assert job.last_error.startswith("import_failed")
    assert not path.exists()
    assert "damaged" in notifier.to(TELEGRAM_ID)[0].text


async def test_path_outside_upload_dir_is_refused(user_id: int, upload_dir: Path) -> None:
    runner = Runner(JobContext(), only(JobKind.ACTIVITY_IMPORT))
    job_id = await enqueue(
        JobKind.ACTIVITY_IMPORT, user_id, {"path": "/etc/passwd", "filename": "a.fit"}
    )
    await runner.run_once()
    job = await get_job(job_id)
    assert job.status is JobStatus.FAILED
    assert job.last_error == "file path outside the upload directory"


async def test_garmin_unavailable_is_retried_with_backoff(
    user_id: int, fake_garmin: FakeGarmin
) -> None:
    from app.garmin.base import GarminUnavailable

    async with session_scope() as session:
        session.add(
            Credential(
                user_id=user_id,
                provider=Provider.GARMIN,
                secret_enc="k-0001",
                last4="0001",
                status=CredentialStatus.VALID,
            )
        )
    fake_garmin.errors["hrv"] = GarminUnavailable("503")
    runner = Runner(JobContext(), only(JobKind.GARMIN_SYNC))
    job_id = await enqueue(JobKind.GARMIN_SYNC, user_id, {})
    await runner.run_once()
    job = await get_job(job_id)
    assert job.status is JobStatus.QUEUED
    assert job.last_error == "garmin_unavailable"
    assert job.run_after > datetime.now(UTC)
    async with session_scope() as session:
        state = await session.get(SyncState, user_id)
    assert state is not None
    assert state.last_error == "garmin_unavailable"


def test_classify_unknown_errors_hide_messages() -> None:
    retry, delay, message = classify(ValueError("user text must not leak"))
    assert (retry, delay, message) == (True, None, "internal: ValueError")


async def test_sync_tick_enqueues_due_users_once(user_id: int) -> None:
    now = datetime.now(UTC)
    async with session_scope() as session:
        session.add(
            Credential(
                user_id=user_id,
                provider=Provider.GARMIN,
                secret_enc="k-0001",
                last4="0001",
                status=CredentialStatus.VALID,
            )
        )
        session.add(SyncState(user_id=user_id, last_sync_at=now - timedelta(hours=3)))
    for _ in range(2):
        async with session_scope() as session:
            await sync_tick(session, now)
    async with session_scope() as session:
        jobs = list(
            await session.scalars(
                select(Job).where(Job.user_id == user_id, Job.kind == JobKind.GARMIN_SYNC)
            )
        )
        assert len(jobs) == 1  # reused while queued
        state = await session.get(SyncState, user_id)
        assert state is not None
        state.last_sync_at = now - timedelta(minutes=5)
        await session.execute(delete(Job).where(Job.user_id == user_id))
    async with session_scope() as session:
        await sync_tick(session, now)
        count = len(list(await session.scalars(select(Job).where(Job.user_id == user_id))))
    assert count == 0  # synced recently
