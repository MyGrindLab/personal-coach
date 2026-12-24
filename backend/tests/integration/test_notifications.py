"""Scheduled flows (T8): notify tick + morning/weekly/key_expiry/review handlers.

Most tests call the tick and handlers directly inside the rolled-back `db` transaction
with a frozen clock. The concurrency test uses real commits (`app_engine`) so two runners
race on the same notification; it deletes its user afterwards.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.coach import service
from app.db.models import (
    Activity,
    ActivitySource,
    ConstraintKind,
    ConstraintSource,
    Credential,
    CredentialStatus,
    HealthConstraint,
    Job,
    JobKind,
    JobStatus,
    Language,
    OnboardingState,
    Provider,
    SentNotification,
    User,
)
from app.db.session import session_scope
from app.domain import notifications as notif
from app.domain.plans import service as plans_service
from app.domain.plans.schema import Plan
from app.jobs import notification_jobs as nj
from app.jobs import queue
from app.jobs.handlers import REGISTRY, JobContext, JobRetryLater, load_handlers
from app.llm.base import LLMUnavailable, Purpose
from app.llm.fake import FakeLLM
from app.notify.base import NotifyBlocked, NotifyError
from app.notify.fake import FakeNotifier
from app.worker.runner import Runner
from app.worker.ticks import TICKS, notify_tick

MONDAY_7AM = datetime(2026, 12, 7, 7, 5, tzinfo=UTC)
SUNDAY_7PM = datetime(2026, 12, 13, 19, 5, tzinfo=UTC)


def ctx(notifier: FakeNotifier, now: datetime) -> JobContext:
    return JobContext(notifier=notifier, clock=lambda: now)


async def make_user(
    db: AsyncSession,
    *,
    telegram_id: int = 88_001,
    tz: str = "UTC",
    state: OnboardingState = OnboardingState.ACTIVE,
    hold: bool = False,
    openai: bool = True,
) -> User:
    user = User(
        telegram_id=telegram_id,
        language=Language.EN,
        timezone=tz,
        onboarding_state=state,
        training_hold=hold,
    )
    db.add(user)
    await db.flush()
    if openai:
        db.add(
            Credential(
                user_id=user.id,
                provider=Provider.OPENAI,
                secret_enc="sk-test-0000",
                last4="0000",
                status=CredentialStatus.VALID,
                meta={},
            )
        )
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


async def jobs_of(db: AsyncSession, user: User, kind: JobKind) -> list[Job]:
    return list(await db.scalars(select(Job).where(Job.user_id == user.id, Job.kind == kind.value)))


async def sent_rows(db: AsyncSession, user: User) -> list[tuple[str, str]]:
    rows = await db.execute(
        select(SentNotification.kind, SentNotification.key).where(
            SentNotification.user_id == user.id
        )
    )
    return [(kind, key) for kind, key in rows.tuples()]


def session_json(day: dt.date, *, rpe: int = 3, type_: str = "easy") -> dict[str, Any]:
    return {
        "date": day.isoformat(),
        "sport": "running",
        "type": type_,
        "title": f"{type_} run",
        "duration_min": 40,
        "intensity": {"hr_zone": 2, "pace_min_km": None, "rpe": rpe},
        "blocks": [],
        "why": "base",
    }


async def active_plan(db: AsyncSession, user: User, days: list[dt.date]) -> None:
    body = Plan.model_validate(
        {
            "title": "Base",
            "rationale": "r",
            "phases": [{"name": "Base", "weeks": 4, "focus": "aerobic"}],
            "weeks": [
                {
                    "index": 1,
                    "start_date": days[0].isoformat(),
                    "focus": "easy",
                    "sessions": [session_json(d) for d in days],
                }
            ],
        }
    )
    plan = await plans_service.save_proposed(db, user.id, body, goal_id=None)
    await plans_service.accept(db, user.id, plan.id)


# --- registry / tick wiring -------------------------------------------------------------


def test_handlers_and_tick_registered() -> None:
    registry = load_handlers()
    assert registry[JobKind.MORNING].run is nj.handle_morning
    assert registry[JobKind.WEEKLY].run is nj.handle_weekly
    assert registry[JobKind.KEY_EXPIRY].run is nj.handle_key_expiry
    assert registry[JobKind.POST_WORKOUT_REVIEW].run is nj.handle_post_workout_review
    assert any(t.run is notify_tick and t.interval_s == 300 for t in TICKS)


# --- morning ----------------------------------------------------------------------------


async def test_repeated_ticks_enqueue_one_morning_job_and_send_once(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await active_plan(db, user, [MONDAY_7AM.date()])
    fake_llm.respond(Purpose.MORNING, "Morning! Easy run today.")

    assert await notify_tick(db, MONDAY_7AM) == 1
    assert await notify_tick(db, MONDAY_7AM + dt.timedelta(minutes=5)) == 0
    [job] = await jobs_of(db, user, JobKind.MORNING)
    assert job.payload == {"key": "2026-12-07"}

    notifier = FakeNotifier()
    await nj.handle_morning(ctx(notifier, MONDAY_7AM), db, job)
    await nj.handle_morning(ctx(notifier, MONDAY_7AM), db, job)  # e.g. a retried job
    [message] = notifier.to(user.telegram_id)
    assert message.text == "Morning! Easy run today."
    assert await sent_rows(db, user) == [("morning", "2026-12-07")]
    # Already sent: the tick doesn't enqueue again even if the job row were gone.
    await db.execute(delete(Job).where(Job.id == job.id))
    assert await notify_tick(db, MONDAY_7AM + dt.timedelta(minutes=10)) == 0


async def test_failed_morning_job_is_not_re_enqueued(db: AsyncSession) -> None:
    user = await make_user(db)
    assert await notify_tick(db, MONDAY_7AM) == 1
    [job] = await jobs_of(db, user, JobKind.MORNING)
    job.status = JobStatus.FAILED
    await db.flush()
    assert await notify_tick(db, MONDAY_7AM + dt.timedelta(minutes=5)) == 0


async def test_tick_ignores_inactive_blocked_and_not_yet_due_users(db: AsyncSession) -> None:
    await make_user(db, telegram_id=88_010, state=OnboardingState.CHATTING)
    blocked = await make_user(db, telegram_id=88_011)
    blocked.bot_blocked_at = MONDAY_7AM
    await make_user(db, telegram_id=88_012, tz="Europe/Moscow")  # 10:05 local: past grace
    honolulu = await make_user(db, telegram_id=88_013, tz="Pacific/Honolulu")  # 21:05 Sunday
    kiritimati = await make_user(db, telegram_id=88_014, tz="Pacific/Kiritimati")  # 21:05 Mon
    await db.flush()
    # Only Honolulu has something due: it's Sunday 21:05 there (weekly).
    assert await notify_tick(db, MONDAY_7AM) == 1
    [weekly] = await jobs_of(db, honolulu, JobKind.WEEKLY)
    assert weekly.payload["key"] == "2026-12-06"
    # At 17:00 UTC it's 07:00 Tuesday at UTC+14 and 07:00 Monday at UTC-10.
    assert await notify_tick(db, datetime(2026, 12, 7, 17, 0, tzinfo=UTC)) == 2
    [kj] = await jobs_of(db, kiritimati, JobKind.MORNING)
    [hj] = await jobs_of(db, honolulu, JobKind.MORNING)
    assert kj.payload["key"] == "2026-12-08"
    assert hj.payload["key"] == "2026-12-07"


async def test_dst_morning_is_due_once_per_local_date(db: AsyncSession) -> None:
    user = await make_user(db, tz="America/New_York")
    user.morning_time = dt.time(1, 30)  # 2027-11-07: 01:30 happens twice
    await db.flush()
    assert await notify_tick(db, datetime(2027, 11, 7, 5, 29, tzinfo=UTC)) == 0
    assert await notify_tick(db, datetime(2027, 11, 7, 5, 30, tzinfo=UTC)) == 1
    assert await notify_tick(db, datetime(2027, 11, 7, 6, 30, tzinfo=UTC)) == 0  # 2nd 01:30
    [job] = await jobs_of(db, user, JobKind.MORNING)
    assert job.payload["key"] == "2027-11-07"


async def test_hold_replaces_morning_plan_with_reminder(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db, hold=True)
    await notify_tick(db, MONDAY_7AM)
    [job] = await jobs_of(db, user, JobKind.MORNING)
    notifier = FakeNotifier()
    await nj.handle_morning(ctx(notifier, MONDAY_7AM), db, job)
    [message] = notifier.to(user.telegram_id)
    assert message.text == service.hold_reminder("en").text
    assert fake_llm.calls == []


async def test_stale_morning_job_is_dropped(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    job = await queue.enqueue(db, JobKind.MORNING, user_id=user.id, payload={"key": "2026-12-06"})
    notifier = FakeNotifier()
    await nj.handle_morning(ctx(notifier, MONDAY_7AM), db, job)
    assert notifier.sent == []
    assert await sent_rows(db, user) == []


async def test_blocked_bot_marks_user_and_stops_ticks(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    fake_llm.respond(Purpose.MORNING, "Morning!")
    await notify_tick(db, MONDAY_7AM)
    [job] = await jobs_of(db, user, JobKind.MORNING)
    notifier = FakeNotifier(errors={user.telegram_id: NotifyBlocked("blocked")})
    await nj.handle_morning(ctx(notifier, MONDAY_7AM), db, job)  # completes, no raise
    assert user.bot_blocked_at == MONDAY_7AM
    assert await sent_rows(db, user) == [("morning", "2026-12-07")]
    await add_garmin(db, user, MONDAY_7AM.date() + dt.timedelta(days=1))
    assert await notify_tick(db, SUNDAY_7PM) == 0  # nothing more for a blocked user


async def test_transient_send_error_retries_the_job(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    fake_llm.respond(Purpose.MORNING, "Morning!")
    job = await queue.enqueue(db, JobKind.MORNING, user_id=user.id, payload={"key": "2026-12-07"})
    notifier = FakeNotifier(errors={user.telegram_id: NotifyError("telegram 502")})
    with pytest.raises(JobRetryLater):
        await nj.handle_morning(ctx(notifier, MONDAY_7AM), db, job)
    # The runner rolls the transaction back, so the claim row disappears with it.


async def test_no_notifier_skips_without_llm_call(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    job = await queue.enqueue(db, JobKind.MORNING, user_id=user.id, payload={"key": "2026-12-07"})
    await nj.handle_morning(JobContext(notifier=None, clock=lambda: MONDAY_7AM), db, job)
    assert fake_llm.calls == []
    assert await sent_rows(db, user) == []


# --- weekly -----------------------------------------------------------------------------


async def test_weekly_creates_validated_next_week_and_sends_summary(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await active_plan(db, user, [dt.date(2026, 12, 8), dt.date(2026, 12, 10)])
    db.add(
        HealthConstraint(
            user_id=user.id,
            kind=ConstraintKind.MAX_RPE,
            value={"rpe": 5},
            source=ConstraintSource.MANUAL,
            description_enc="doctor",
        )
    )
    await db.flush()
    monday = dt.date(2026, 12, 14)
    fake_llm.respond(
        Purpose.PLAN_GENERATE,
        {
            "index": 2,
            "start_date": monday.isoformat(),
            "focus": "f",
            "sessions": [
                session_json(monday),
                session_json(monday + dt.timedelta(days=2), rpe=9, type_="interval"),
            ],
        },
    )
    fake_llm.respond(Purpose.WEEKLY, "Good week.")

    assert await notify_tick(db, SUNDAY_7PM) == 1
    assert await notify_tick(db, SUNDAY_7PM + dt.timedelta(minutes=5)) == 0
    [job] = await jobs_of(db, user, JobKind.WEEKLY)
    assert job.payload == {"key": "2026-12-13"}
    notifier = FakeNotifier()
    await nj.handle_weekly(ctx(notifier, SUNDAY_7PM), db, job)
    calls = len(fake_llm.calls)
    await nj.handle_weekly(ctx(notifier, SUNDAY_7PM), db, job)  # duplicate: a no-op
    assert len(fake_llm.calls) == calls

    rows = await plans_service.sessions_between(db, user.id, monday, monday + dt.timedelta(days=6))
    assert len(rows) == 2
    rpes = [plans_service.session_body(r).intensity.rpe for r in rows]
    assert all(rpe is None or rpe <= 5 for rpe in rpes)  # the rpe 9 one was replaced
    [message] = notifier.to(user.telegram_id)
    assert message.text.startswith("Good week.")
    assert "14.12" in message.text
    assert message.buttons is not None
    assert message.buttons[-1][0].callback_data == "ob:pc"
    assert len(fake_llm.calls_for(Purpose.PLAN_GENERATE)) == 2  # generation + one re-ask


async def test_weekly_with_summary_off_still_plans_next_week(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    user.weekly_summary_enabled = False
    await active_plan(db, user, [dt.date(2026, 12, 8)])
    monday = dt.date(2026, 12, 14)
    fake_llm.respond(
        Purpose.PLAN_GENERATE,
        {
            "index": 2,
            "start_date": monday.isoformat(),
            "focus": "f",
            "sessions": [session_json(monday)],
        },
    )
    await notify_tick(db, SUNDAY_7PM)
    [job] = await jobs_of(db, user, JobKind.WEEKLY)
    notifier = FakeNotifier()
    await nj.handle_weekly(ctx(notifier, SUNDAY_7PM), db, job)
    assert notifier.sent == []
    assert len(await plans_service.sessions_between(db, user.id, monday, monday)) == 1
    assert fake_llm.calls_for(Purpose.WEEKLY) == []


async def test_weekly_on_hold_sends_reminder_and_plans_nothing(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db, hold=True)
    await active_plan(db, user, [dt.date(2026, 12, 8)])
    await notify_tick(db, SUNDAY_7PM)
    [job] = await jobs_of(db, user, JobKind.WEEKLY)
    notifier = FakeNotifier()
    await nj.handle_weekly(ctx(notifier, SUNDAY_7PM), db, job)
    [message] = notifier.to(user.telegram_id)
    assert service.hold_reminder("en").text in message.text
    assert fake_llm.calls == []
    monday = dt.date(2026, 12, 14)
    assert await plans_service.sessions_between(db, user.id, monday, monday) == []


async def test_weekly_retries_when_openai_is_down(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await active_plan(db, user, [dt.date(2026, 12, 8)])
    fake_llm.respond(Purpose.PLAN_GENERATE, LLMUnavailable("down"))
    job = await queue.enqueue(db, JobKind.WEEKLY, user_id=user.id, payload={"key": "2026-12-13"})
    job.attempts = 1
    with pytest.raises(JobRetryLater):
        await nj.handle_weekly(ctx(FakeNotifier(), SUNDAY_7PM), db, job)


# --- key expiry -------------------------------------------------------------------------


@pytest.mark.parametrize(("days_left", "threshold"), [(7, 7), (3, 3), (1, 1), (0, 0), (-1, 0)])
async def test_key_expiry_warning_once_per_threshold(
    db: AsyncSession, days_left: int, threshold: int
) -> None:
    user = await make_user(db)
    expires = MONDAY_7AM.date() + dt.timedelta(days=days_left)
    await add_garmin(db, user, expires)
    assert await notify_tick(db, MONDAY_7AM) == 2  # morning + key_expiry
    assert await notify_tick(db, MONDAY_7AM + dt.timedelta(hours=1)) == 0
    [job] = await jobs_of(db, user, JobKind.KEY_EXPIRY)
    assert job.payload["threshold"] == threshold
    notifier = FakeNotifier()
    await nj.handle_key_expiry(ctx(notifier, MONDAY_7AM), db, job)
    await nj.handle_key_expiry(ctx(notifier, MONDAY_7AM), db, job)
    [message] = notifier.to(user.telegram_id)
    assert expires.isoformat() in message.text
    assert message.buttons is not None
    assert message.buttons[0][0].web_app_url == "https://mini-app.test/#/connect"
    assert ("key_expiry", notif.expiry_key(expires, threshold)) in await sent_rows(db, user)


async def test_key_expiry_walks_7_3_1_0(db: AsyncSession) -> None:
    user = await make_user(db)
    expires = dt.date(2026, 12, 14)
    await add_garmin(db, user, expires)
    notifier = FakeNotifier()
    for day in range(7, 16):  # Dec 7 .. Dec 15 at 12:00 UTC
        now = datetime(2026, 12, day, 12, 0, tzinfo=UTC)
        await notify_tick(db, now)
        for job in await jobs_of(db, user, JobKind.KEY_EXPIRY):
            if job.status is JobStatus.QUEUED:
                await nj.handle_key_expiry(ctx(notifier, now), db, job)
                job.status = JobStatus.DONE
        await db.flush()
    keys = sorted(key for kind, key in await sent_rows(db, user) if kind == "key_expiry")
    assert keys == sorted(f"exp:2026-12-14:{n}" for n in (7, 3, 1, 0))
    assert len(notifier.to(user.telegram_id)) == 4


async def test_key_expiry_without_https_mini_app_has_no_button(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import config

    monkeypatch.setenv("MINI_APP_URL", "http://localhost:5173")
    config.get_settings.cache_clear()
    user = await make_user(db)
    await add_garmin(db, user, MONDAY_7AM.date() + dt.timedelta(days=1))
    await notify_tick(db, MONDAY_7AM)
    [job] = await jobs_of(db, user, JobKind.KEY_EXPIRY)
    notifier = FakeNotifier()
    await nj.handle_key_expiry(ctx(notifier, MONDAY_7AM), db, job)
    [message] = notifier.to(user.telegram_id)
    assert message.buttons is None


async def test_key_expiry_skipped_when_key_was_replaced(db: AsyncSession) -> None:
    user = await make_user(db)
    credential = await add_garmin(db, user, MONDAY_7AM.date() + dt.timedelta(days=3))
    await notify_tick(db, MONDAY_7AM)
    [job] = await jobs_of(db, user, JobKind.KEY_EXPIRY)
    credential.meta = {"key_expires_at": "2027-12-01"}
    await db.flush()
    notifier = FakeNotifier()
    await nj.handle_key_expiry(ctx(notifier, MONDAY_7AM), db, job)
    assert notifier.sent == []


# --- post-workout review ----------------------------------------------------------------


async def _activity(db: AsyncSession, user: User) -> Activity:
    activity = Activity(
        user_id=user.id,
        source=ActivitySource.GARMIN,
        external_id="a1",
        start_time=MONDAY_7AM - dt.timedelta(hours=1),
        sport="running",
        duration_s=1800,
        distance_m=5000,
    )
    db.add(activity)
    await db.flush()
    return activity


async def test_review_sent_once_per_activity(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    activity = await _activity(db, user)
    fake_llm.respond(Purpose.REVIEW, "Nice run.")
    first = await queue.enqueue(
        db, JobKind.POST_WORKOUT_REVIEW, user_id=user.id, payload={"activity_id": activity.id}
    )
    second = await queue.enqueue(
        db, JobKind.POST_WORKOUT_REVIEW, user_id=user.id, payload={"activity_id": activity.id}
    )
    notifier = FakeNotifier()
    await nj.handle_post_workout_review(ctx(notifier, MONDAY_7AM), db, first)
    await nj.handle_post_workout_review(ctx(notifier, MONDAY_7AM), db, second)
    [message] = notifier.to(user.telegram_id)
    assert message.text == "Nice run."
    assert activity.reviewed_at is not None
    assert await sent_rows(db, user) == [("review", str(activity.id))]
    assert len(fake_llm.calls_for(Purpose.REVIEW)) == 1


async def test_review_skipped_on_hold_and_for_inactive_users(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    notifier = FakeNotifier()
    for telegram_id, kwargs in (
        (88_020, {"hold": True}),
        (88_021, {"state": OnboardingState.NEW}),
        (88_022, {"state": OnboardingState.CHATTING, "openai": False}),
    ):
        user = await make_user(db, telegram_id=telegram_id, **kwargs)  # type: ignore[arg-type]
        activity = await _activity(db, user)
        job = await queue.enqueue(
            db, JobKind.POST_WORKOUT_REVIEW, user_id=user.id, payload={"activity_id": activity.id}
        )
        await nj.handle_post_workout_review(ctx(notifier, MONDAY_7AM), db, job)
    assert notifier.sent == []
    assert fake_llm.calls == []


async def test_chatting_user_gets_a_review_without_a_plan(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    """Reviews need a connected coach, not an accepted plan (morning/weekly do)."""
    user = await make_user(db, telegram_id=88_030, state=OnboardingState.CHATTING)
    fake_llm.respond(Purpose.REVIEW, "Good easy run.")
    activity = await _activity(db, user)
    job = await queue.enqueue(
        db, JobKind.POST_WORKOUT_REVIEW, user_id=user.id, payload={"activity_id": activity.id}
    )
    notifier = FakeNotifier()
    await nj.handle_post_workout_review(ctx(notifier, MONDAY_7AM), db, job)
    [message] = notifier.to(user.telegram_id)
    assert message.text == "Good easy run."


# --- two workers ------------------------------------------------------------------------


@pytest.fixture
async def committed_user(app_engine: AsyncEngine) -> AsyncIterator[int]:
    async with session_scope() as session:
        user = User(
            telegram_id=88_100,
            timezone="UTC",
            language=Language.EN,
            onboarding_state=OnboardingState.ACTIVE,
        )
        session.add(user)
        await session.flush()
        uid = user.id
    try:
        yield uid
    finally:
        async with session_scope() as session:
            await session.execute(delete(User).where(User.id == uid))


async def test_two_workers_racing_on_one_morning_send_once(
    committed_user: int, fake_llm: FakeLLM
) -> None:
    """Two jobs for the same (user, morning, date) claimed by two runners at once."""
    for _ in range(2):
        async with session_scope() as session:
            await queue.enqueue(
                session, JobKind.MORNING, user_id=committed_user, payload={"key": "2026-12-07"}
            )
    notifier = FakeNotifier()
    registry = {JobKind.MORNING.value: REGISTRY[JobKind.MORNING]}
    worker_a = Runner(ctx(notifier, MONDAY_7AM), registry)
    worker_b = Runner(ctx(notifier, MONDAY_7AM), registry)
    results = await asyncio.gather(worker_a.run_once(), worker_b.run_once())
    assert all(job_id is not None for job_id in results)
    assert len(notifier.to(88_100)) == 1  # no OpenAI key: the deterministic template
    async with session_scope() as session:
        statuses = list(
            await session.scalars(select(Job.status).where(Job.user_id == committed_user))
        )
        sent = await session.scalar(
            select(func.count())
            .select_from(SentNotification)
            .where(SentNotification.user_id == committed_user)
        )
    assert statuses == [JobStatus.DONE, JobStatus.DONE]
    assert sent == 1


async def test_morning_without_openai_key_sends_the_template(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db, openai=False)
    await active_plan(db, user, [MONDAY_7AM.date()])
    job = await queue.enqueue(db, JobKind.MORNING, user_id=user.id, payload={"key": "2026-12-07"})
    notifier = FakeNotifier()
    await nj.handle_morning(ctx(notifier, MONDAY_7AM), db, job)
    [message] = notifier.to(user.telegram_id)
    assert "easy run" in message.text  # readiness + planned session, plus the key notice
    assert fake_llm.calls == []
