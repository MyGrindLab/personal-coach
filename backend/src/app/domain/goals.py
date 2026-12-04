"""Goals: the LLM assessment schema and the draft → proposed → active → archived lifecycle."""

from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Goal, GoalStatus


class GoalNotFound(LookupError):
    pass


class GoalTarget(BaseModel):
    distance_km: float | None
    target_time_s: int | None = Field(description="target finish time in seconds")
    event_date: dt.date | None
    metric: str | None = Field(description="other measurable target, e.g. '10 pull-ups'")


class GoalAssessment(BaseModel):
    """LLM output for `goal_assessment` (strict: all fields present, nullable)."""

    sport: str = Field(description="e.g. running, cycling, triathlon, strength")
    target: GoalTarget = Field(description="the goal as the user stated it")
    realistic: bool
    reason: str = Field(description="1-2 sentences with numbers, in the user's language")
    adjusted_target: GoalTarget | None = Field(
        description="a realistic alternative when realistic=false, else null"
    )
    adjusted_description: str | None = Field(
        description="the adjusted goal as one sentence in the user's language, or null"
    )


def _target_json(target: GoalTarget | None) -> dict[str, Any] | None:
    return None if target is None else target.model_dump(mode="json")


async def create_proposed(
    session: AsyncSession, user_id: int, description: str, assessment: GoalAssessment
) -> Goal:
    """Store the stated goal with its assessment; older draft/proposed goals are archived."""
    await _archive(session, user_id, (GoalStatus.DRAFT, GoalStatus.PROPOSED))
    goal = Goal(
        user_id=user_id,
        status=GoalStatus.PROPOSED,
        sport=assessment.sport[:64] or None,
        description=description.strip(),
        target=_target_json(assessment.target) or {},
        assessment={
            "realistic": assessment.realistic,
            "reason": assessment.reason,
            "adjusted_target": _target_json(assessment.adjusted_target),
            "adjusted_description": assessment.adjusted_description,
        },
    )
    session.add(goal)
    await session.flush()
    return goal


async def accept(session: AsyncSession, user_id: int, goal_id: int, *, use_adjusted: bool) -> Goal:
    """Accept a proposed goal: adjusted target (use_adjusted=True) or "Keep mine".
    Archives the old active goal."""
    goal = await session.get(Goal, goal_id)
    if goal is None or goal.user_id != user_id:
        raise GoalNotFound(f"goal {goal_id}")
    assessment = goal.assessment or {}
    if use_adjusted and assessment.get("adjusted_target"):
        goal.target = dict(assessment["adjusted_target"])
        adjusted_description = assessment.get("adjusted_description")
        if isinstance(adjusted_description, str) and adjusted_description.strip():
            goal.description = adjusted_description.strip()
    await _archive(session, user_id, (GoalStatus.ACTIVE,), keep=goal.id)
    goal.status = GoalStatus.ACTIVE
    await session.flush()
    return goal


async def active_goal(session: AsyncSession, user_id: int) -> Goal | None:
    row: Goal | None = await session.scalar(
        select(Goal)
        .where(Goal.user_id == user_id, Goal.status == GoalStatus.ACTIVE)
        .order_by(Goal.id.desc())
        .limit(1)
    )
    return row


async def _archive(
    session: AsyncSession,
    user_id: int,
    statuses: tuple[GoalStatus, ...],
    *,
    keep: int | None = None,
) -> None:
    for goal in await session.scalars(
        select(Goal).where(Goal.user_id == user_id, Goal.status.in_(statuses))
    ):
        if goal.id != keep:
            goal.status = GoalStatus.ARCHIVED
    await session.flush()
