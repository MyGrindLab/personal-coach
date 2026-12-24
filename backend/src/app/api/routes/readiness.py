from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.api.schemas import ReadinessOut
from app.api.services.me import user_today
from app.domain.readiness import readiness_for

router = APIRouter(tags=["readiness"])


@router.get("/readiness/today")
async def get_readiness_today(user: UserDep, session: SessionDep) -> ReadinessOut:
    """Today in the user's time zone; scored by `domain/readiness.py` (shared with the coach)."""
    result = await readiness_for(session, user.id, user_today(user))
    return ReadinessOut.model_validate(result.model_dump())
