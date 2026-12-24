"""A Garmin key past its `key_expires_at` is marked `expired` (the Mini App reads the
credential status): by the day-0/past expiry warning job and by the sync tick."""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.services.me import build_me
from app.db.models import (
    Credential,
    CredentialStatus,
    Job,
    JobKind,
    Language,
    OnboardingState,
    Provider,
    User,
)
from app.domain import notifications as notif
from app.jobs import notification_jobs as nj
from app.jobs.handlers import JobContext
from app.notify.fake import FakeNotifier
from app.worker.ticks import notify_tick, sync_tick

MONDAY_7AM = datetime(2026, 12, 7, 7, 5, tzinfo=UTC)
TODAY = MONDAY_7AM.date()


async def make_user(db: AsyncSession, *, telegram_id: int = 66_401, tz: str = "UTC") -> User:
    user = User(
        telegram_id=telegram_id,
        language=Language.EN,
        timezone=tz,
        onboarding_state=OnboardingState.ACTIVE,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)
    return user


async def add_garmin(db: AsyncSession, user: User, expires: dt.date) -> Credential:
    credential = Credential(
        user_id=user.id,
        provider=Provider.GARMIN,
        secret_enc="garmin-key",
        last4="1234",
        status=CredentialStatus.VALID,
        meta={"key_expires_at": expires.isoformat()},
    )
    db.add(credential)
    await db.flush()
    return credential


async def expiry_job(db: AsyncSession, user: User) -> Job:
    await notify_tick(db, MONDAY_7AM)
    [job] = await db.scalars(
        select(Job).where(Job.user_id == user.id, Job.kind == JobKind.KEY_EXPIRY.value)
    )
    return job


async def run_job(db: AsyncSession, job: Job) -> FakeNotifier:
    notifier = FakeNotifier()
    await nj.handle_key_expiry(JobContext(notifier=notifier, clock=lambda: MONDAY_7AM), db, job)
    return notifier


async def test_past_expiry_warning_marks_key_expired(db: AsyncSession) -> None:
    user = await make_user(db)
    credential = await add_garmin(db, user, TODAY - dt.timedelta(days=1))
    job = await expiry_job(db, user)
    assert job.payload["threshold"] == 0

    notifier = await run_job(db, job)

    assert len(notifier.to(user.telegram_id)) == 1  # the warning is still sent
    assert credential.status is CredentialStatus.EXPIRED
    me = await build_me(db, user)
    assert me.connections.garmin.status == "expired"


async def test_day_zero_warning_keeps_key_valid(db: AsyncSession) -> None:
    user = await make_user(db)
    credential = await add_garmin(db, user, TODAY)  # last day the key works
    notifier = await run_job(db, await expiry_job(db, user))
    assert len(notifier.to(user.telegram_id)) == 1
    assert credential.status is CredentialStatus.VALID


async def test_marked_expired_even_when_warning_already_sent(db: AsyncSession) -> None:
    user = await make_user(db)
    credential = await add_garmin(db, user, TODAY - dt.timedelta(days=2))
    job = await expiry_job(db, user)
    assert await notif.claim(db, user.id, notif.NotificationKind.KEY_EXPIRY, job.payload["key"])
    notifier = await run_job(db, job)
    assert notifier.sent == []
    assert credential.status is CredentialStatus.EXPIRED


async def test_invalid_key_is_not_relabelled(db: AsyncSession) -> None:
    user = await make_user(db)
    credential = await add_garmin(db, user, TODAY - dt.timedelta(days=1))
    job = await expiry_job(db, user)
    credential.status = CredentialStatus.INVALID
    await db.flush()
    await run_job(db, job)
    assert credential.status is CredentialStatus.INVALID


@pytest.mark.parametrize(
    ("tz", "expected"),
    [
        ("UTC", CredentialStatus.EXPIRED),  # local Dec 7: Dec 6 is past
        ("America/Los_Angeles", CredentialStatus.VALID),  # local still Dec 6 (day 0)
    ],
)
async def test_sync_tick_marks_past_keys_expired_and_skips_them(
    db: AsyncSession, tz: str, expected: CredentialStatus
) -> None:
    user = await make_user(db, tz=tz)
    credential = await add_garmin(db, user, TODAY - dt.timedelta(days=1))
    await sync_tick(db, MONDAY_7AM)
    assert credential.status is expected
    synced = list(
        await db.scalars(
            select(Job).where(Job.user_id == user.id, Job.kind == JobKind.GARMIN_SYNC.value)
        )
    )
    assert len(synced) == (0 if expected is CredentialStatus.EXPIRED else 1)


async def test_sync_tick_leaves_future_keys_alone(db: AsyncSession) -> None:
    user = await make_user(db)
    credential = await add_garmin(db, user, TODAY + dt.timedelta(days=30))
    await sync_tick(db, MONDAY_7AM)
    assert credential.status is CredentialStatus.VALID
