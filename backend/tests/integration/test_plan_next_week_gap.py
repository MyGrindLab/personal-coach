"""Regression: a plan accepted mid-week leaves the tail of the following week uncovered;
the weekly job must fill only those days, once, and never touch existing sessions."""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import service
from app.coach.service import Status
from app.db.models import (
    ConstraintKind,
    ConstraintSource,
    Credential,
    CredentialStatus,
    HealthConstraint,
    Language,
    Provider,
    SessionStatus,
    User,
)
from app.domain.plans import service as plans_service
from app.domain.plans.schema import Plan, Session
from app.llm.base import Purpose
from app.llm.fake import FakeLLM

WEDNESDAY = datetime(2026, 12, 9, 6, 0, tzinfo=UTC).date()  # plan generated + accepted
PLAN_START = WEDNESDAY + dt.timedelta(days=1)  # Thu Dec 10; 14-day window to Wed Dec 23
NEXT_MONDAY = dt.date(2026, 12, 21)  # the weekly job's target week: Dec 21..27


def d(day: int) -> dt.date:
    return dt.date(2026, 12, day)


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


def week_json(index: int, start: dt.date, days: list[dt.date], **kw: Any) -> dict[str, Any]:
    return {
        "index": index,
        "start_date": start.isoformat(),
        "focus": "f",
        "sessions": [session_json(day, **kw) for day in days],
    }


async def make_user(db: AsyncSession) -> User:
    user = User(telegram_id=77_301, language=Language.EN, timezone="UTC")
    db.add(user)
    await db.flush()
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
    return user


async def accept_midweek_plan(db: AsyncSession, user: User) -> None:
    """Window Thu Dec 10 .. Wed Dec 23; the last detailed session is Tue Dec 22."""
    body = Plan.model_validate(
        {
            "title": "Base",
            "rationale": "r",
            "phases": [{"name": "Base", "weeks": 4, "focus": "aerobic"}],
            "weeks": [
                week_json(1, PLAN_START, [d(10), d(12), d(15)]),
                week_json(2, d(17), [d(17), d(19), d(22)]),
            ],
        }
    )
    plan = await plans_service.save_proposed(db, user.id, body, goal_id=None)
    await plans_service.accept(db, user.id, plan.id)


async def dates(db: AsyncSession, user: User, start: dt.date, end: dt.date) -> list[dt.date]:
    return [row.date for row in await plans_service.sessions_between(db, user.id, start, end)]


async def test_fills_only_uncovered_days_after_midweek_accept(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await accept_midweek_plan(db, user)
    assert await dates(db, user, NEXT_MONDAY, d(27)) == [d(22)]  # the bug: week mostly empty
    # The model proposes the whole week; only the uncovered tail (23..27) may be added.
    fake_llm.respond(
        Purpose.PLAN_GENERATE, week_json(9, NEXT_MONDAY, [d(21), d(22), d(23), d(25), d(27)])
    )

    outcome = await service.plan_next_week(db, user, week_start=NEXT_MONDAY)

    assert outcome.status is Status.OK
    assert sorted(row.date for row in outcome.sessions) == [d(23), d(25), d(27)]
    # Dec 21 is a rest day inside the plan's own window; Dec 22 keeps its original session.
    assert await dates(db, user, NEXT_MONDAY, d(27)) == [d(22), d(23), d(25), d(27)]
    [call] = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    assert "2026-12-23..2026-12-27" in call.messages[-1].content
    plan = await plans_service.active_plan(db, user.id)
    assert plan is not None
    week = Plan.model_validate(plan.body).weeks[-1]
    assert (week.index, week.start_date) == (3, NEXT_MONDAY)


async def test_repeat_call_is_a_noop(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await accept_midweek_plan(db, user)
    # The filled tail ends with rest days (no session on 26/27): still must not refill.
    fake_llm.respond(Purpose.PLAN_GENERATE, week_json(9, NEXT_MONDAY, [d(23), d(25)]))
    first = await service.plan_next_week(db, user, week_start=NEXT_MONDAY)
    assert len(first.sessions) == 2

    again = await service.plan_next_week(db, user, week_start=NEXT_MONDAY)

    assert again.status is Status.OK
    assert again.sessions == []
    assert len(fake_llm.calls_for(Purpose.PLAN_GENERATE)) == 1  # no second LLM call
    assert await dates(db, user, NEXT_MONDAY, d(27)) == [d(22), d(23), d(25)]


async def test_week_covered_by_the_plan_makes_no_llm_call(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await accept_midweek_plan(db, user)
    outcome = await service.plan_next_week(db, user, week_start=d(14))  # Dec 14..20: in window
    assert outcome.sessions == []
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE) == []


async def test_existing_done_and_skipped_sessions_are_never_touched(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await accept_midweek_plan(db, user)
    plan = await plans_service.active_plan(db, user.id)
    assert plan is not None
    # History rows in the gap (e.g. logged off-plan): their days are taken.
    [done, skipped] = await plans_service.add_sessions(
        db, plan, [Session.model_validate(session_json(day)) for day in (d(24), d(26))]
    )
    done.status = SessionStatus.DONE
    skipped.status = SessionStatus.SKIPPED
    await db.flush()
    done_payload, skipped_payload = dict(done.payload), dict(skipped.payload)
    fake_llm.respond(
        Purpose.PLAN_GENERATE,
        week_json(9, NEXT_MONDAY, [d(23), d(24), d(25), d(26), d(27)], type_="tempo"),
    )

    outcome = await service.plan_next_week(db, user, week_start=NEXT_MONDAY)

    assert sorted(row.date for row in outcome.sessions) == [d(23), d(25), d(27)]
    assert (done.status, done.payload) == (SessionStatus.DONE, done_payload)
    assert (skipped.status, skipped.payload) == (SessionStatus.SKIPPED, skipped_payload)


async def test_gap_sessions_go_through_the_validator(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await accept_midweek_plan(db, user)
    db.add(
        HealthConstraint(
            user_id=user.id,
            kind=ConstraintKind.MAX_RPE,
            value={"rpe": 5},
            source=ConstraintSource.MANUAL,
            description_enc="doctor said so",
        )
    )
    await db.flush()
    fake_llm.respond(
        Purpose.PLAN_GENERATE, week_json(9, NEXT_MONDAY, [d(23), d(25)], rpe=9, type_="interval")
    )

    outcome = await service.plan_next_week(db, user, week_start=NEXT_MONDAY)

    assert outcome.replaced == 2
    for row in outcome.sessions:
        body = plans_service.session_body(row)
        assert body.intensity.rpe is None or body.intensity.rpe <= 5


async def test_fully_uncovered_week_is_filled_whole(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await accept_midweek_plan(db, user)
    fake_llm.respond(
        Purpose.PLAN_GENERATE, week_json(9, d(28), [d(28), d(30), dt.date(2027, 1, 2)])
    )
    outcome = await service.plan_next_week(db, user, week_start=d(28))
    assert len(outcome.sessions) == 3
