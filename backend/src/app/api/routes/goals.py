from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.api.schemas import GoalOut
from app.api.services import training as service

router = APIRouter(tags=["goals"])


@router.get("/goals/active")
async def get_active_goal(user: UserDep, session: SessionDep) -> GoalOut:
    return await service.active_goal(session, user)
