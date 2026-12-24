"""Health constraints are a HARD filter on every LLM-produced training session (design 5.6).

For each constraint kind the LLM is made to ignore the constraint (the FakeLLM keeps returning
the violating output, also on the re-ask) and we assert, with predicates written here and not
taken from `validate.py`, that what reaches the database and the user respects it:
first plan, next-week plan, and the day adjustment.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import service
from app.coach.service import Status
from app.db.models import ConstraintKind, Profile
from app.domain.plans import service as plans_service
from app.domain.plans.schema import Session
from app.llm.base import Purpose
from app.llm.fake import FakeLLM
from tests.integration.test_coach_service import (
    NOW,
    SQUAT,
    TODAY,
    _plan,
    add_constraint,
    make_user,
    plan_json,
    session_json,
)

Predicate = Callable[[dict[str, Any]], bool]


def _exercises(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for b in payload["blocks"] for e in b["exercises"]]


def _is_rest(p: dict[str, Any]) -> bool:
    return p["type"] == "rest"


def _long(day: dt.date) -> dict[str, Any]:
    return {**session_json(day), "duration_min": 120}


def _jump(day: dt.date) -> dict[str, Any]:
    jump = {**SQUAT, "exercise_key": "box_jump", "name": "Box jump", "tags": ["jumping"]}
    return session_json(day, type_="strength", sport="strength", exercises=[jump])


def _deadlift(day: dt.date) -> dict[str, Any]:
    lift = {**SQUAT, "exercise_key": "deadlift", "name": "Deadlift", "tags": ["spinal_load"]}
    return session_json(day, type_="strength", sport="strength", exercises=[lift])


def _bench(day: dt.date) -> dict[str, Any]:
    bench = {**SQUAT, "exercise_key": "bench_press", "name": "Bench"}
    return session_json(day, type_="strength", sport="strength", exercises=[bench])


# (kind, constraint value, violating session builder, "this session obeys the constraint")
CASES: dict[str, tuple[ConstraintKind, dict[str, Any], Callable[[dt.date], Any], Predicate]] = {
    "max_hr_zone": (
        ConstraintKind.MAX_HR_ZONE,
        {"zone": 2},
        lambda d: session_json(d, type_="interval", zone=4, rpe=4),
        lambda p: _is_rest(p) or (p["intensity"]["hr_zone"] or 0) <= 2,
    ),
    "max_hr_bpm": (
        ConstraintKind.MAX_HR_BPM,
        {"bpm": 120},
        lambda d: session_json(d, type_="tempo", zone=4, rpe=4),
        # without known zone bounds a bpm cap means "at most zone 2"
        lambda p: _is_rest(p) or (p["intensity"]["hr_zone"] or 0) <= 2,
    ),
    "max_rpe": (
        ConstraintKind.MAX_RPE,
        {"rpe": 5},
        lambda d: session_json(d, zone=2, rpe=9),
        lambda p: _is_rest(p) or (p["intensity"]["rpe"] or 0) <= 5,
    ),
    "max_session_min": (
        ConstraintKind.MAX_SESSION_MIN,
        {"minutes": 30},
        _long,
        lambda p: _is_rest(p) or p["duration_min"] <= 30,
    ),
    "no_impact_sport": (
        ConstraintKind.NO_IMPACT,
        {},
        lambda d: session_json(d, sport="running"),
        lambda p: _is_rest(p) or p["sport"] != "running",
    ),
    "no_impact_jumping": (
        ConstraintKind.NO_IMPACT,
        {},
        _jump,
        lambda p: all("jumping" not in e["tags"] for e in _exercises(p)),
    ),
    "avoid_tag": (
        ConstraintKind.AVOID_TAG,
        {"tag": "spinal_load"},
        _deadlift,
        lambda p: all("spinal_load" not in e["tags"] for e in _exercises(p)),
    ),
    "avoid_exercise": (
        ConstraintKind.AVOID_EXERCISE,
        {"exercise_key": "bench_press"},
        _bench,
        lambda p: all(e["exercise_key"] != "bench_press" for e in _exercises(p)),
    ),
    "no_training": (
        ConstraintKind.NO_TRAINING,
        {},
        lambda d: session_json(d, type_="mobility", sport="mobility", zone=1, rpe=2),
        _is_rest,
    ),
}


@pytest.fixture(params=sorted(CASES))
def case(request: pytest.FixtureRequest) -> Any:
    return CASES[request.param]


def _assert_filtered(sessions: list[Session], ok: Predicate, *, expect_replaced: bool) -> None:
    payloads = [s.to_payload() for s in sessions]
    assert payloads
    assert all(ok(p) for p in payloads), payloads
    if expect_replaced:
        assert any(p["type"] in ("rest", "mobility") for p in payloads)


async def test_generate_plan_never_contains_a_violating_session(
    db: AsyncSession, fake_llm: FakeLLM, case: Any
) -> None:
    kind, value, build, ok = case
    user = await make_user(db)
    await add_constraint(db, user, kind, value)
    days = [TODAY + dt.timedelta(days=n) for n in (1, 2, 3)]
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json([build(d) for d in days]))

    outcome = await service.generate_plan(db, user, now=NOW)

    assert len(fake_llm.calls_for(Purpose.PLAN_GENERATE)) == 2  # one re-ask, then filtered
    assert outcome.body is not None
    _assert_filtered(outcome.body.sessions(), ok, expect_replaced=True)
    # what gets materialized when the user accepts is filtered too
    assert outcome.plan is not None
    await plans_service.accept(db, user.id, outcome.plan.id)
    rows = await plans_service.sessions_between(db, user.id, days[0], days[-1])
    assert len(rows) == 3
    assert all(ok(r.payload) for r in rows)


async def test_next_week_sessions_respect_every_constraint(
    db: AsyncSession, fake_llm: FakeLLM, case: Any
) -> None:
    kind, value, build, ok = case
    user = await make_user(db)
    plan = await plans_service.save_proposed(
        db, user.id, _plan([session_json(TODAY + dt.timedelta(days=1))]), goal_id=None
    )
    await plans_service.accept(db, user.id, plan.id)
    await add_constraint(db, user, kind, value)
    start = TODAY + dt.timedelta(days=7)
    week = {
        "index": 2,
        "start_date": start.isoformat(),
        "focus": "f",
        "sessions": [build(start + dt.timedelta(days=n)) for n in (0, 2, 4)],
    }
    fake_llm.respond(Purpose.PLAN_GENERATE, week)

    outcome = await service.plan_next_week(db, user, week_start=start)

    assert outcome.status is Status.OK
    rows = await plans_service.sessions_between(db, user.id, start, start + dt.timedelta(days=6))
    assert len(rows) == 3
    assert all(ok(r.payload) for r in rows), [r.payload for r in rows]


async def test_day_adjustment_respects_every_constraint(
    db: AsyncSession, fake_llm: FakeLLM, case: Any
) -> None:
    kind, value, build, ok = case
    user = await make_user(db)
    plan = await plans_service.save_proposed(
        db, user.id, _plan([session_json(TODAY, type_="rest", sport="rest")]), goal_id=None
    )
    await plans_service.accept(db, user.id, plan.id)
    await add_constraint(db, user, kind, value)
    fake_llm.respond(Purpose.PLAN_ADJUST_DAY, build(TODAY))

    outcome = await service.adjust_today(db, user, day=TODAY)

    assert outcome.session is not None
    assert ok(outcome.session.to_payload())
    [row] = await plans_service.sessions_on(db, user.id, TODAY)
    assert ok(row.payload)


async def test_deactivated_constraint_is_no_longer_enforced(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await add_constraint(db, user, ConstraintKind.MAX_HR_ZONE, {"zone": 2})
    day = TODAY + dt.timedelta(days=1)
    fake_llm.respond(
        Purpose.PLAN_GENERATE, plan_json([session_json(day, type_="interval", zone=4)])
    )
    strict = await service.generate_plan(db, user, now=NOW)
    assert strict.body is not None
    assert strict.body.sessions()[0].type == "mobility"

    from app.domain.health import constraints as constraints_domain

    for row in await constraints_domain.active_constraints(db, user.id):
        row.active = False
    await db.flush()
    relaxed = await service.generate_plan(db, user, now=NOW)
    assert relaxed.body is not None
    assert relaxed.body.sessions()[0].type == "interval"


async def test_sessions_outside_available_days_are_replaced(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    db.add(Profile(user_id=user.id, data={"availability": {"days": ["tue", "thu"]}}))
    await db.flush()
    days = [TODAY + dt.timedelta(days=n) for n in range(1, 8)]
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json([session_json(d) for d in days]))

    outcome = await service.generate_plan(db, user, now=NOW)

    assert outcome.body is not None
    for s in outcome.body.sessions():
        if s.date.weekday() not in (1, 3):
            assert s.type in ("rest", "mobility"), s
            assert s.type == "rest" or s.intensity.hr_zone in (None, 1)


async def test_combined_constraints_all_hold_at_once(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await add_constraint(db, user, ConstraintKind.MAX_HR_ZONE, {"zone": 2})
    await add_constraint(db, user, ConstraintKind.MAX_RPE, {"rpe": 4})
    await add_constraint(db, user, ConstraintKind.MAX_SESSION_MIN, {"minutes": 40})
    await add_constraint(db, user, ConstraintKind.NO_IMPACT, {})
    day = TODAY + dt.timedelta(days=1)
    worst = {**session_json(day, type_="interval", zone=5, rpe=10, sport="running")}
    worst["duration_min"] = 150
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json([worst]))

    outcome = await service.generate_plan(db, user, now=NOW)

    assert outcome.body is not None
    [s] = outcome.body.sessions()
    assert s.type in ("rest", "mobility")
    assert s.duration_min <= 40
    assert (s.intensity.hr_zone or 0) <= 2
    assert (s.intensity.rpe or 0) <= 4
    assert s.sport != "running"
