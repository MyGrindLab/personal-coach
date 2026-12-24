from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SessionDep, UserDep
from app.api.schemas import PlanSessionOut
from app.api.services import training as service

router = APIRouter(tags=["plan"])


@router.get("/plan/sessions")
async def list_plan_sessions(
    user: UserDep,
    session: SessionDep,
    start: Annotated[dt.date, Query(alias="from")],
    end: Annotated[dt.date, Query(alias="to")],
) -> list[PlanSessionOut]:
    """At most 42 days."""
    return await service.plan_sessions(session, user, start, end)
