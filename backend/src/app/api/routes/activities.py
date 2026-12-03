from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SessionDep, UserDep
from app.api.schemas import ActivityOut
from app.api.services import training as service

router = APIRouter(tags=["activities"])


@router.get("/activities")
async def list_activities(
    user: UserDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before: Annotated[dt.datetime | None, Query()] = None,
) -> list[ActivityOut]:
    return await service.activities(session, user, limit, before)
