"""Read models for the Mini App: active goal, plan sessions, metrics, activities."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import not_found, validation_error
from app.api.schemas import ActivityOut, DailyMetricOut, GoalOut, PlanSessionOut, WeeklyLoadOut
from app.api.services.me import user_today, user_zone
from app.db.models import (
    Activity,
    DailyMetric,
    Goal,
    GoalStatus,
    Plan,
    PlanSession,
    PlanStatus,
    User,
)

MAX_PLAN_RANGE_DAYS = 42
MAX_METRICS_RANGE_DAYS = 180


def check_range(start: dt.date, end: dt.date, max_days: int) -> None:
    if start > end:
        raise validation_error("`from` must not be after `to`", **{"from": "after to"})
    if (end - start).days + 1 > max_days:
        raise validation_error(f"range is longer than {max_days} days", to=f"max {max_days} days")


async def active_goal(session: AsyncSession, user: User) -> GoalOut:
    goal = await session.scalar(
        select(Goal)
        .where(Goal.user_id == user.id, Goal.status == GoalStatus.ACTIVE)
        .order_by(Goal.created_at.desc(), Goal.id.desc())
        .limit(1)
    )
    if goal is None:
        raise not_found("no active goal")
    return GoalOut(
        id=goal.id,
        status=goal.status,
        sport=goal.sport or "",
        description=goal.description,
        target=goal.target or {},
        assessment=goal.assessment,
    )


async def plan_sessions(
    session: AsyncSession, user: User, start: dt.date, end: dt.date
) -> list[PlanSessionOut]:
    """Sessions of the user's active plan(s) in [start, end]."""
    check_range(start, end, MAX_PLAN_RANGE_DAYS)
    rows = await session.scalars(
        select(PlanSession)
        .join(Plan, Plan.id == PlanSession.plan_id)
        .where(
            PlanSession.user_id == user.id,
            Plan.status == PlanStatus.ACTIVE,
            PlanSession.date >= start,
            PlanSession.date <= end,
        )
        .order_by(PlanSession.date, PlanSession.id)
    )
    return [
        PlanSessionOut(id=row.id, date=row.date, status=row.status, session=row.payload)
        for row in rows
    ]


def _sleep_hours(seconds: int | None) -> float | None:
    return None if seconds is None else round(seconds / 3600, 2)


async def daily_metrics(
    session: AsyncSession, user: User, start: dt.date, end: dt.date
) -> list[DailyMetricOut]:
    check_range(start, end, MAX_METRICS_RANGE_DAYS)
    rows = await session.scalars(
        select(DailyMetric)
        .where(DailyMetric.user_id == user.id, DailyMetric.date >= start, DailyMetric.date <= end)
        .order_by(DailyMetric.date)
    )
    return [
        DailyMetricOut(
            date=row.date,
            sleep_h=_sleep_hours(row.sleep_s),
            sleep_score=row.sleep_score,
            hrv_avg=row.hrv_avg,
            hrv_status=row.hrv_status,
            bb_max=row.bb_max,
            bb_min=row.bb_min,
            resting_hr=row.resting_hr,
            stress_avg=row.stress_avg,
            steps=row.steps,
            vo2max=row.vo2max,
            weight_kg=row.weight_kg,
        )
        for row in rows
    ]


def week_start(day: dt.date) -> dt.date:
    """Monday of `day`'s ISO week."""
    return day - dt.timedelta(days=day.weekday())


async def weekly_load(session: AsyncSession, user: User, weeks: int) -> list[WeeklyLoadOut]:
    """One row per Monday-start week (user's time zone), oldest first, empty weeks as zeros."""
    zone = user_zone(user)
    first_week = week_start(user_today(user)) - dt.timedelta(weeks=weeks - 1)
    since = dt.datetime.combine(first_week, dt.time(0), tzinfo=zone)

    local_week = func.date_trunc("week", func.timezone(zone.key, Activity.start_time))
    stmt = (
        select(
            local_week.label("week"),
            func.coalesce(func.sum(Activity.duration_s), 0.0),
            func.coalesce(func.sum(Activity.distance_m), 0.0),
            func.count(Activity.id),
            func.sum(Activity.training_load),
        )
        .where(Activity.user_id == user.id, Activity.start_time >= since)
        .group_by(local_week)
    )
    by_week: dict[dt.date, WeeklyLoadOut] = {}
    for week, duration_s, distance_m, count, load in (await session.execute(stmt)).all():
        start = week.date() if isinstance(week, dt.datetime) else week
        by_week[start] = WeeklyLoadOut(
            week_start=start,
            duration_min=round(float(duration_s) / 60, 1),
            distance_km=round(float(distance_m) / 1000, 2),
            sessions=int(count),
            training_load=round(float(load), 1) if load is not None else None,
        )
    result: list[WeeklyLoadOut] = []
    for index in range(weeks):
        start = first_week + dt.timedelta(weeks=index)
        result.append(
            by_week.get(start)
            or WeeklyLoadOut(
                week_start=start, duration_min=0, distance_km=0, sessions=0, training_load=None
            )
        )
    return result


async def activities(
    session: AsyncSession, user: User, limit: int, before: dt.datetime | None
) -> list[ActivityOut]:
    """Newest first; `before` (exclusive) pages backwards. A naive `before` is taken as UTC."""
    stmt = select(Activity).where(Activity.user_id == user.id)
    if before is not None:
        if before.tzinfo is None:
            before = before.replace(tzinfo=dt.UTC)
        stmt = stmt.where(Activity.start_time < before)
    rows = await session.scalars(
        stmt.order_by(Activity.start_time.desc(), Activity.id.desc()).limit(limit)
    )
    return [
        ActivityOut(
            id=row.id,
            start_time=row.start_time,
            sport=row.sport or "",
            duration_s=row.duration_s,
            distance_m=row.distance_m,
            avg_hr=row.avg_hr,
            training_load=row.training_load,
        )
        for row in rows
    ]
