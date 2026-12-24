"""Plan persistence: proposed → active (materialized into `plan_sessions`) → superseded.

Functions only flush; the caller owns the transaction.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan, PlanSession, PlanStatus, SessionStatus
from app.domain.plans.schema import Plan as PlanBody
from app.domain.plans.schema import Session


class PlanNotFound(LookupError):
    pass


async def save_proposed(
    session: AsyncSession, user_id: int, body: PlanBody, *, goal_id: int | None
) -> Plan:
    """Store a new proposed version; older proposed versions become superseded."""
    version = await session.scalar(
        select(func.coalesce(func.max(Plan.version), 0)).where(Plan.user_id == user_id)
    )
    for old in await session.scalars(
        select(Plan).where(Plan.user_id == user_id, Plan.status == PlanStatus.PROPOSED)
    ):
        old.status = PlanStatus.SUPERSEDED
    row = Plan(
        user_id=user_id,
        goal_id=goal_id,
        version=int(version or 0) + 1,
        status=PlanStatus.PROPOSED,
        body=body.to_payload(),
    )
    session.add(row)
    await session.flush()
    return row


async def latest_proposed(session: AsyncSession, user_id: int) -> Plan | None:
    row: Plan | None = await session.scalar(
        select(Plan)
        .where(Plan.user_id == user_id, Plan.status == PlanStatus.PROPOSED)
        .order_by(Plan.version.desc())
        .limit(1)
    )
    return row


async def active_plan(session: AsyncSession, user_id: int) -> Plan | None:
    row: Plan | None = await session.scalar(
        select(Plan)
        .where(Plan.user_id == user_id, Plan.status == PlanStatus.ACTIVE)
        .order_by(Plan.version.desc())
        .limit(1)
    )
    return row


async def accept(session: AsyncSession, user_id: int, plan_id: int) -> Plan:
    """Activate a proposed plan and materialize its sessions.

    The previous active plan is superseded and its still-`planned` sessions from the new
    plan's first day on are removed (done/skipped history stays).
    """
    plan = await session.get(Plan, plan_id)
    if plan is None or plan.user_id != user_id:
        raise PlanNotFound(f"plan {plan_id}")
    if plan.status is PlanStatus.ACTIVE:
        return plan
    body = PlanBody.model_validate(plan.body)
    sessions = body.sessions()
    first_day = min((s.date for s in sessions), default=None)
    for old in await session.scalars(
        select(Plan).where(
            Plan.user_id == user_id, Plan.status == PlanStatus.ACTIVE, Plan.id != plan.id
        )
    ):
        old.status = PlanStatus.SUPERSEDED
    if first_day is not None:
        await session.execute(
            delete(PlanSession).where(
                PlanSession.user_id == user_id,
                PlanSession.date >= first_day,
                PlanSession.status == SessionStatus.PLANNED,
            )
        )
    plan.status = PlanStatus.ACTIVE
    plan.accepted_at = datetime.now(UTC)
    await add_sessions(session, plan, sessions)
    return plan


async def add_sessions(
    session: AsyncSession, plan: Plan, sessions: Sequence[Session]
) -> list[PlanSession]:
    rows = [
        PlanSession(plan_id=plan.id, user_id=plan.user_id, date=s.date, payload=s.to_payload())
        for s in sessions
    ]
    session.add_all(rows)
    await session.flush()
    return rows


async def sessions_between(
    session: AsyncSession, user_id: int, start: dt.date, end: dt.date
) -> list[PlanSession]:
    """Inclusive range, ordered by date."""
    result = await session.scalars(
        select(PlanSession)
        .where(PlanSession.user_id == user_id, PlanSession.date.between(start, end))
        .order_by(PlanSession.date, PlanSession.id)
    )
    return list(result)


async def sessions_on(session: AsyncSession, user_id: int, day: dt.date) -> list[PlanSession]:
    return await sessions_between(session, user_id, day, day)


def session_body(row: PlanSession) -> Session:
    return Session.model_validate(row.payload)


async def replace_session(session: AsyncSession, row: PlanSession, new: Session) -> PlanSession:
    """Overwrite a planned session (adjust-today / validator fix) and mark it `modified`."""
    row.payload = new.to_payload()
    if row.status is SessionStatus.PLANNED:
        row.status = SessionStatus.MODIFIED
    await session.flush()
    return row
