from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.api.schemas import ConstraintOut, ConstraintPatch
from app.api.services import profile as service

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/constraints")
async def list_constraints(user: UserDep, session: SessionDep) -> list[ConstraintOut]:
    return await service.list_constraints(session, user)


@router.patch("/constraints/{constraint_id}")
async def patch_constraint(
    constraint_id: int, body: ConstraintPatch, user: UserDep, session: SessionDep
) -> ConstraintOut:
    return await service.set_constraint_active(session, user, constraint_id, body.active)
