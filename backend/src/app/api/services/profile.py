"""Profile (`profiles.data` + encrypted `health_enc`) and health constraints."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import not_found
from app.api.schemas import ConstraintOut, ProfileHealth, ProfileOut, ProfilePatch
from app.db.models import HealthConstraint, JobKind, Profile, User
from app.jobs import queue

HEALTH_KEYS = ("injuries", "health_issues", "medications", "preferences")


def _to_out(profile: Profile | None) -> ProfileOut:
    data: dict[str, Any] = dict(profile.data) if profile else {}
    skipped_raw = data.pop("skipped", None)
    skipped = [str(item) for item in skipped_raw] if isinstance(skipped_raw, list) else []
    health_raw = (profile.health_enc if profile else None) or {}
    health = ProfileHealth(
        **{
            key: health_raw.get(key) if isinstance(health_raw.get(key), str) else None
            for key in HEALTH_KEYS
        }
    )
    return ProfileOut(data=data, health=health, skipped=skipped)


async def get_profile(session: AsyncSession, user: User) -> ProfileOut:
    return _to_out(await session.get(Profile, user.id))


async def update_profile(session: AsyncSession, user: User, patch: ProfilePatch) -> ProfileOut:
    """Shallow merge of `data` and `health`; `skipped` replaces the list.

    A changed health field enqueues `constraints_extract` (design 4, `PATCH /profile`).
    """
    profile = await session.get(Profile, user.id)
    if profile is None:
        profile = Profile(user_id=user.id, data={})
        session.add(profile)

    data = dict(profile.data or {})
    if patch.data is not None:
        data.update(patch.data.model_dump(exclude_unset=True, mode="json"))
    if patch.skipped is not None:
        data["skipped"] = list(dict.fromkeys(patch.skipped))
    profile.data = data  # reassign: JSONB is not mutation-tracked

    health_changed = False
    if patch.health is not None:
        changes = patch.health.model_dump(exclude_unset=True)
        current = dict(profile.health_enc or {})
        health_changed = any(current.get(key) != value for key, value in changes.items())
        if health_changed:
            current.update(changes)
            profile.health_enc = current

    await session.flush()
    if health_changed:
        await queue.enqueue_unique(
            session,
            JobKind.CONSTRAINTS_EXTRACT,
            user_id=user.id,
            payload={"source": "profile"},
        )
    await session.commit()
    return _to_out(profile)


def _constraint_out(row: HealthConstraint) -> ConstraintOut:
    return ConstraintOut(
        id=row.id,
        kind=row.kind,
        value=row.value,
        description=row.description_enc or "",
        source=row.source,
        active=row.active,
    )


async def list_constraints(session: AsyncSession, user: User) -> list[ConstraintOut]:
    rows = await session.scalars(
        select(HealthConstraint)
        .where(HealthConstraint.user_id == user.id)
        .order_by(HealthConstraint.active.desc(), HealthConstraint.id)
    )
    return [_constraint_out(row) for row in rows]


async def set_constraint_active(
    session: AsyncSession, user: User, constraint_id: int, active: bool
) -> ConstraintOut:
    row = await session.get(HealthConstraint, constraint_id)
    if row is None or row.user_id != user.id:
        raise not_found("no such constraint")
    row.active = active
    await session.commit()
    return _constraint_out(row)
