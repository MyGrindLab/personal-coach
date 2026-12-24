"""Read endpoints: goal, plan sessions, daily metrics, weekly load, activities, readiness."""

from __future__ import annotations

import datetime as dt
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Activity,
    ActivitySource,
    Checkin,
    DailyMetric,
    Goal,
    GoalStatus,
    Plan,
    PlanSession,
    PlanStatus,
    User,
)
from tests.integration.api.conftest import error_code, make_user

TODAY = dt.datetime.now(dt.UTC).date()

SESSION: dict[str, Any] = {
    "date": "2026-12-01",
    "sport": "running",
    "type": "easy",
    "title": "Easy run",
    "duration_min": 40,
    "intensity": {"hr_zone": 2, "pace_min_km": None, "rpe": 4},
    "blocks": [],
    "why": "aerobic base",
}


# --- goals -------------------------------------------------------------------------


async def test_no_active_goal_is_404(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    db.add(Goal(user_id=user.id, status=GoalStatus.ARCHIVED, description="old"))
    await db.flush()
    response = await client.get("/api/v1/goals/active", headers=auth)
    assert response.status_code == 404
    assert error_code(response) == "not_found"


async def test_active_goal(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    goal = Goal(
        user_id=user.id,
        status=GoalStatus.ACTIVE,
        sport="running",
        description="Sub-50 10k",
        target={"distance_km": 10, "target_time_s": 3000, "event_date": "2027-04-01"},
        assessment={"realistic": True, "reason": "ok", "adjusted_target": None},
    )
    db.add(goal)
    await db.flush()
    response = await client.get("/api/v1/goals/active", headers=auth)
    assert response.json() == {
        "id": goal.id,
        "status": "active",
        "sport": "running",
        "description": "Sub-50 10k",
        "target": {"distance_km": 10, "target_time_s": 3000, "event_date": "2027-04-01"},
        "assessment": {"realistic": True, "reason": "ok", "adjusted_target": None},
    }


# --- plan ---------------------------------------------------------------------------------


async def test_plan_sessions_only_from_active_plan_in_range(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    active = Plan(user_id=user.id, status=PlanStatus.ACTIVE, body={})
    old = Plan(user_id=user.id, status=PlanStatus.SUPERSEDED, body={})
    db.add_all([active, old])
    await db.flush()
    keep = PlanSession(
        plan_id=active.id, user_id=user.id, date=dt.date(2026, 12, 1), payload=SESSION
    )
    db.add_all(
        [
            keep,
            PlanSession(
                plan_id=active.id, user_id=user.id, date=dt.date(2026, 11, 1), payload=SESSION
            ),
            PlanSession(
                plan_id=old.id, user_id=user.id, date=dt.date(2026, 12, 2), payload=SESSION
            ),
        ]
    )
    await db.flush()
    response = await client.get("/api/v1/plan/sessions?from=2026-11-30&to=2026-12-06", headers=auth)
    assert response.status_code == 200
    assert response.json() == [
        {"id": keep.id, "date": "2026-12-01", "status": "planned", "session": SESSION}
    ]


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("from=2026-12-01&to=2027-01-12", "to"),  # 43 days
        ("from=2026-12-07&to=2026-12-01", "from"),
        ("to=2026-12-07", "from"),
        ("from=2026-12-01&to=tomorrow", "to"),
    ],
)
async def test_plan_sessions_range_validation(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], query: str, field: str
) -> None:
    response = await client.get(f"/api/v1/plan/sessions?{query}", headers=auth)
    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert field in response.json()["error"]["fields"]


async def test_plan_range_of_42_days_is_ok(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    response = await client.get("/api/v1/plan/sessions?from=2026-12-01&to=2027-01-11", headers=auth)
    assert response.status_code == 200


# --- metrics ------------------------------------------------------------------------------


async def test_daily_metrics(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    db.add_all(
        [
            DailyMetric(
                user_id=user.id, date=dt.date(2026, 12, 1), sleep_s=27000, hrv_avg=55.5, bb_max=80
            ),
            DailyMetric(user_id=user.id, date=dt.date(2026, 12, 2)),
            DailyMetric(user_id=user.id, date=dt.date(2026, 12, 9), steps=1),
        ]
    )
    await db.flush()
    response = await client.get("/api/v1/metrics/daily?from=2026-12-01&to=2026-12-07", headers=auth)
    rows = response.json()
    assert [r["date"] for r in rows] == ["2026-12-01", "2026-12-02"]
    assert rows[0]["sleep_h"] == 7.5
    assert rows[0]["hrv_avg"] == 55.5
    assert rows[1] == {
        "date": "2026-12-02",
        **dict.fromkeys(
            [
                "sleep_h",
                "sleep_score",
                "hrv_avg",
                "hrv_status",
                "bb_max",
                "bb_min",
                "resting_hr",
                "stress_avg",
                "steps",
                "vo2max",
                "weight_kg",
            ]
        ),
    }


async def test_daily_metrics_max_range(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    ok = await client.get("/api/v1/metrics/daily?from=2026-01-01&to=2026-06-29", headers=auth)
    too_long = await client.get("/api/v1/metrics/daily?from=2026-01-01&to=2026-06-30", headers=auth)
    assert ok.status_code == 200
    assert too_long.status_code == 422


def _activity(user: User, start: dt.datetime, **kw: Any) -> Activity:
    return Activity(
        user_id=user.id,
        source=ActivitySource.UPLOAD,
        start_time=start,
        sport=kw.pop("sport", "running"),
        **kw,
    )


async def test_weekly_load_groups_by_local_monday(
    client: httpx.AsyncClient, db: AsyncSession, auth: dict[str, str]
) -> None:
    user = await make_user(db, 1001, timezone="Pacific/Kiritimati")  # UTC+14
    zone = dt.timezone(dt.timedelta(hours=14))
    today = dt.datetime.now(zone).date()
    monday = today - dt.timedelta(days=today.weekday())
    this_week = dt.datetime.combine(monday, dt.time(0, 30), tzinfo=zone)
    db.add_all(
        [
            _activity(user, this_week, duration_s=3600, distance_m=10000, training_load=80),
            _activity(user, this_week + dt.timedelta(hours=1), duration_s=1800, distance_m=5000),
            # Sunday 23:30 local of the previous week (Sunday 09:30 UTC)
            _activity(user, this_week - dt.timedelta(hours=1), duration_s=600),
            _activity(user, this_week - dt.timedelta(weeks=20), duration_s=600),  # out of window
        ]
    )
    await db.flush()
    rows = (await client.get("/api/v1/metrics/weekly-load?weeks=3", headers=auth)).json()
    assert [r["week_start"] for r in rows] == [
        (monday - dt.timedelta(weeks=2)).isoformat(),
        (monday - dt.timedelta(weeks=1)).isoformat(),
        monday.isoformat(),
    ]
    assert rows[0] == {
        "week_start": rows[0]["week_start"],
        "duration_min": 0,
        "distance_km": 0,
        "sessions": 0,
        "training_load": None,
    }
    assert rows[1]["sessions"] == 1
    assert rows[1]["duration_min"] == 10
    assert rows[2] == {
        "week_start": monday.isoformat(),
        "duration_min": 90,
        "distance_km": 15,
        "sessions": 2,
        "training_load": 80,
    }


async def test_weekly_load_bounds(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    default = await client.get("/api/v1/metrics/weekly-load", headers=auth)
    assert len(default.json()) == 12
    bad = await client.get("/api/v1/metrics/weekly-load?weeks=0", headers=auth)
    assert bad.status_code == 422
    assert "weeks" in bad.json()["error"]["fields"]


# --- activities --------------------------------------------------------------------------


async def test_activities_newest_first_with_paging(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    base = dt.datetime(2026, 11, 1, 7, 0, tzinfo=dt.UTC)
    rows = [
        _activity(user, base + dt.timedelta(days=i), duration_s=1000.0 + i, avg_hr=140)
        for i in range(5)
    ]
    other = await make_user(db, 1002)
    db.add_all([*rows, _activity(other, base)])
    await db.flush()

    page = (await client.get("/api/v1/activities?limit=2", headers=auth)).json()
    assert [a["id"] for a in page] == [rows[4].id, rows[3].id]
    assert page[0] == {
        "id": rows[4].id,
        "start_time": "2026-11-05T07:00:00Z",
        "sport": "running",
        "duration_s": 1004.0,
        "distance_m": None,
        "avg_hr": 140,
        "training_load": None,
    }
    before = page[-1]["start_time"]
    rest = (await client.get("/api/v1/activities", params={"before": before}, headers=auth)).json()
    assert [a["id"] for a in rest] == [rows[2].id, rows[1].id, rows[0].id]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "before=yesterday"])
async def test_activities_validation(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], query: str
) -> None:
    response = await client.get(f"/api/v1/activities?{query}", headers=auth)
    assert response.status_code == 422


# --- readiness -----------------------------------------------------------------------------


async def test_readiness_unknown_without_data(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    response = await client.get("/api/v1/readiness/today", headers=auth)
    assert response.json() == {
        "date": TODAY.isoformat(),
        "score": None,
        "label": "unknown",
        "factors": [],
    }


async def test_readiness_from_metrics_and_checkin(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    for days_ago in range(1, 8):
        db.add(
            DailyMetric(
                user_id=user.id,
                date=TODAY - dt.timedelta(days=days_ago),
                hrv_avg=60,
                resting_hr=50,
            )
        )
    db.add(
        DailyMetric(
            user_id=user.id,
            date=TODAY,
            hrv_avg=63,
            resting_hr=50,
            sleep_s=8 * 3600,
            sleep_score=85,
            bb_max=85,
        )
    )
    await db.flush()
    body = (await client.get("/api/v1/readiness/today", headers=auth)).json()
    assert body["label"] == "high"
    hrv = next(f for f in body["factors"] if f["name"] == "hrv")
    assert hrv == {"name": "hrv", "value": 63.0, "baseline": 60.0, "effect": "positive"}

    db.add(
        Checkin(
            user_id=user.id,
            local_date=TODAY,
            text_enc="knee hurts",
            parsed={"fatigue": 3, "pain_locations": ["knee"]},
        )
    )
    await db.flush()
    body = (await client.get("/api/v1/readiness/today", headers=auth)).json()
    assert body["label"] == "low"
    assert body["score"] <= 40
