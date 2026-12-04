"""Garmin sync service + `garmin_sync` handler against coach_test, with FakeGarmin."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Activity,
    ActivitySource,
    Credential,
    CredentialStatus,
    DailyMetric,
    Job,
    JobKind,
    Physiology,
    Plan,
    PlanSession,
    Provider,
    SessionStatus,
    SyncState,
    User,
)
from app.garmin.base import ActivityPage, GarminAuthError, GarminError, GarminUnavailable
from app.garmin.fake import FakeGarmin
from app.garmin.sync import GarminNotConnected, sync_user
from app.jobs import queue
from app.jobs.garmin_jobs import handle_garmin_sync
from app.jobs.handlers import REGISTRY, JobContext, JobPermanentError, JobRetryLater
from app.notify.fake import FakeNotifier
from tests.fitgen import build_fit

FIXTURES = Path(__file__).parent.parent / "fixtures" / "garmin"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
TODAY = date(2026, 11, 30)


def load(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text())


async def make_user(
    db: AsyncSession,
    *,
    backfill_done: bool = True,
    status: CredentialStatus = CredentialStatus.VALID,
) -> User:
    user = User(telegram_id=55_000 + id(db) % 1000, timezone="UTC")
    db.add(user)
    await db.flush()
    db.add(
        Credential(
            user_id=user.id,
            provider=Provider.GARMIN,
            secret_enc="garmin-key-0001",
            last4="0001",
            status=status,
            meta={"key_expires_at": "2027-06-01"},
        )
    )
    db.add(
        SyncState(
            user_id=user.id, backfill_done=backfill_done, last_success_at=NOW - timedelta(hours=2)
        )
    )
    await db.flush()
    return user


def fill(fake: FakeGarmin) -> None:
    fake.sleep[TODAY] = load("sleep")
    fake.hrv_by_day[TODAY] = load("hrv")
    fake.body_battery_data = load("body_battery")
    fake.daily_summaries_data = load("daily_summaries")
    fake.stress_data = load("stress")
    fake.vo2max_data = load("vo2max")
    fake.hr_zones_data = load("hr_zones")
    fake.activity_pages = [ActivityPage(items=load("activities_search"))]
    fake.activity_details["17001"] = load("activity_details")
    fake.fit_files["17001"] = build_fit(datetime(2026, 11, 30, 6, 0, tzinfo=UTC), laps=3)


async def review_jobs(db: AsyncSession, user: User) -> list[Job]:
    return list(
        await db.scalars(
            select(Job).where(Job.user_id == user.id, Job.kind == JobKind.POST_WORKOUT_REVIEW)
        )
    )


async def test_sync_writes_metrics_physiology_activities_and_reviews(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    fill(fake_garmin)
    user = await make_user(db)
    result = await sync_user(db, user.id, now=NOW)

    assert (result.start, result.end, result.backfill) == (date(2026, 11, 28), TODAY, False)
    assert [args[0] for args in fake_garmin.called("daily_sleep")] == [
        date(2026, 11, 28),
        date(2026, 11, 29),
        TODAY,
    ]

    today = await db.get(DailyMetric, (user.id, TODAY))
    assert today is not None
    assert today.sleep_s == 27000
    assert today.sleep_score == 82
    assert today.hrv_avg == 63.0  # HRV endpoint beats sleep's avgOvernightHrv
    assert today.hrv_status == "BALANCED"
    assert today.resting_hr == 48
    assert (today.bb_max, today.bb_min) == (92, 25)
    assert today.steps == 4321
    assert today.stress_avg is None
    assert set(today.raw) >= {"sleep", "hrv", "daily_summary", "body_battery"}
    assert today.raw["sleep"]["sleepLevels"] == [
        {"startGMT": "2026-11-29T23:00:00.0", "activityLevel": 1.0}
    ]
    yesterday = await db.get(DailyMetric, (user.id, date(2026, 11, 29)))
    assert yesterday is not None
    assert (yesterday.steps, yesterday.stress_avg, yesterday.vo2max) == (10234, 31, 51.4)

    physiology = await db.get(Physiology, user.id)
    assert physiology is not None
    assert (physiology.max_hr, physiology.lthr, physiology.source) == (190, 168, "garmin")
    assert physiology.hr_zones is not None
    assert len(physiology.hr_zones) == 5

    activities = {
        a.external_id: a
        for a in await db.scalars(select(Activity).where(Activity.user_id == user.id))
    }
    assert set(activities) == {"17001", "17000"}
    run = activities["17001"]
    assert run.source is ActivitySource.GARMIN
    assert run.sport == "running"
    assert run.training_load == 95.3
    assert run.hr_zone_s == [60.0, 600.0, 900.0, 240.0, 0.0]  # Garmin's own split
    assert run.laps is not None
    assert len(run.laps) == 3  # from the FIT
    assert activities["17000"].laps is None  # no FIT available -> summary only

    reviews = await review_jobs(db, user)
    assert [job.payload for job in reviews] == [{"activity_id": run.id}]  # 17000 is >48 h old
    assert result.new_activity_ids == [run.id, activities["17000"].id]

    state = await db.get(SyncState, user.id)
    assert state is not None
    assert state.last_success_at == NOW
    assert state.last_error is None


async def test_second_sync_is_incremental_and_idempotent(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    fill(fake_garmin)
    user = await make_user(db)
    await sync_user(db, user.id, now=NOW)
    details_calls = len(fake_garmin.called("activity"))
    again = await sync_user(db, user.id, now=NOW + timedelta(hours=2))
    assert again.new_activity_ids == []
    assert len(fake_garmin.called("activity")) == details_calls  # known ids aren't re-fetched
    assert len(await review_jobs(db, user)) == 1
    count = len(list(await db.scalars(select(Activity).where(Activity.user_id == user.id))))
    assert count == 2


async def test_first_sync_is_a_backfill_without_reviews(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    fill(fake_garmin)
    user = await make_user(db, backfill_done=False)
    result = await sync_user(db, user.id, now=NOW)
    assert result.backfill
    assert result.start == TODAY - timedelta(days=27)
    assert len(fake_garmin.called("daily_sleep")) == 28
    assert await review_jobs(db, user) == []
    state = await db.get(SyncState, user.id)
    assert state is not None
    assert state.backfill_done


async def test_explicit_backfill_days(db: AsyncSession, fake_garmin: FakeGarmin) -> None:
    user = await make_user(db)
    result = await sync_user(db, user.id, backfill_days=7, now=NOW)
    assert (result.start, result.backfill) == (TODAY - timedelta(days=6), True)


async def test_garmin_activity_matching_an_upload_is_not_duplicated(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    fill(fake_garmin)
    user = await make_user(db)
    db.add(
        Activity(
            user_id=user.id,
            source=ActivitySource.UPLOAD,
            start_time=datetime(2026, 11, 30, 6, 0, 40, tzinfo=UTC),  # within 60 s
            sport="running",
            file_sha256="a" * 64,
        )
    )
    await db.flush()
    result = await sync_user(db, user.id, now=NOW)
    assert len(result.new_activity_ids) == 1  # only the strength session
    assert ("17001",) not in fake_garmin.called("activity")


async def test_new_activity_marks_plan_session_done(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    fill(fake_garmin)
    user = await make_user(db)
    plan = Plan(user_id=user.id, body={})
    db.add(plan)
    await db.flush()
    run_session = PlanSession(
        plan_id=plan.id, user_id=user.id, date=TODAY, payload={"sport": "run", "type": "easy"}
    )
    ride_session = PlanSession(
        plan_id=plan.id, user_id=user.id, date=TODAY, payload={"sport": "cycling"}
    )
    db.add_all([ride_session, run_session])
    await db.flush()
    await sync_user(db, user.id, now=NOW)
    await db.refresh(run_session)
    await db.refresh(ride_session)
    assert run_session.status is SessionStatus.DONE
    assert run_session.activity_id is not None
    assert ride_session.status is SessionStatus.PLANNED


@pytest.mark.parametrize("status", [CredentialStatus.INVALID, CredentialStatus.EXPIRED, None])
async def test_not_connected(
    db: AsyncSession, fake_garmin: FakeGarmin, status: CredentialStatus | None
) -> None:
    if status is None:
        user = User(telegram_id=55_999)
        db.add(user)
        await db.flush()
    else:
        user = await make_user(db, status=status)
    with pytest.raises(GarminNotConnected):
        await sync_user(db, user.id, now=NOW)
    assert fake_garmin.calls == []


async def test_one_failing_endpoint_does_not_fail_the_sync(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    fill(fake_garmin)
    fake_garmin.errors["stress"] = GarminError("HTTP 400")
    user = await make_user(db)
    result = await sync_user(db, user.id, now=NOW)
    assert len(result.new_activity_ids) == 2


async def test_token_is_cached_encrypted_on_the_credential(db: AsyncSession) -> None:
    """The DB token store round-trips through `bearer_enc`."""
    from app.garmin.base import GarminToken
    from app.garmin.tokens import CredentialTokenStore

    user = await make_user(db)
    store = CredentialTokenStore(db, user.id)
    assert await store.load() is None
    token = GarminToken(bearer="jwt.bearer.value", expires_at=NOW + timedelta(hours=24))
    await store.save(token)
    assert await store.load() == token
    raw = await db.scalar(
        text("SELECT bearer_enc FROM credentials WHERE user_id = :uid AND provider = 'garmin'"),
        {"uid": user.id},
    )
    assert raw is not None
    assert "jwt.bearer.value" not in raw


# --- handler ----------------------------------------------------------------------------


async def _job(db: AsyncSession, user: User, payload: dict[str, Any] | None = None) -> Job:
    job = await queue.enqueue(db, JobKind.GARMIN_SYNC, user_id=user.id, payload=payload)
    return job


def ctx(notifier: FakeNotifier | None = None) -> JobContext:
    return JobContext(notifier=notifier, clock=lambda: NOW)


async def test_handler_runs_sync_with_backfill_payload(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    user = await make_user(db)
    await handle_garmin_sync(ctx(), db, await _job(db, user, {"backfill_days": 5}))
    assert len(fake_garmin.called("daily_sleep")) == 5


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (GarminUnavailable("503"), JobRetryLater),
        (GarminAuthError("401"), JobPermanentError),
    ],
)
async def test_handler_classifies_errors(
    db: AsyncSession,
    fake_garmin: FakeGarmin,
    error: Exception,
    expected: type[Exception],
) -> None:
    fake_garmin.errors["hrv"] = error
    user = await make_user(db)
    with pytest.raises(expected):
        await handle_garmin_sync(ctx(), db, await _job(db, user))


async def test_auth_failure_marks_key_invalid_and_notifies_once(
    db: AsyncSession, fake_garmin: FakeGarmin
) -> None:
    spec = REGISTRY[JobKind.GARMIN_SYNC]
    assert spec.on_failure is not None
    notifier = FakeNotifier()
    user = await make_user(db)
    job = await _job(db, user)
    job.last_error = "garmin_auth_failed"
    try:
        raise JobPermanentError("garmin_auth_failed") from GarminAuthError("401")
    except JobPermanentError as exc:
        error = exc
    await spec.on_failure(ctx(notifier), db, job, error, True)
    await spec.on_failure(ctx(notifier), db, job, error, True)

    credential = await db.get(Credential, (user.id, Provider.GARMIN))
    assert credential is not None
    assert credential.status is CredentialStatus.INVALID
    assert credential.bearer_enc is None
    assert len(notifier.to(user.telegram_id)) == 1
    assert "Garmin" in notifier.to(user.telegram_id)[0].text
    state = await db.get(SyncState, user.id)
    assert state is not None
    assert state.last_error == "garmin_auth_failed"
    assert state.last_sync_at == NOW
