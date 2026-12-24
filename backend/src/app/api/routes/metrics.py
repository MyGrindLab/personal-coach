from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SessionDep, UserDep
from app.api.schemas import DailyMetricOut, WeeklyLoadOut
from app.api.services import training as service

router = APIRouter(prefix="/metrics", tags=["metrics"])


@router.get("/daily")
async def list_daily_metrics(
    user: UserDep,
    session: SessionDep,
    start: Annotated[dt.date, Query(alias="from")],
    end: Annotated[dt.date, Query(alias="to")],
) -> list[DailyMetricOut]:
    """At most 180 days."""
    return await service.daily_metrics(session, user, start, end)


@router.get("/weekly-load")
async def list_weekly_load(
    user: UserDep,
    session: SessionDep,
    weeks: Annotated[int, Query(ge=1, le=52)] = 12,
) -> list[WeeklyLoadOut]:
    return await service.weekly_load(session, user, weeks)
