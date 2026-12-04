from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.api.schemas import JobOut
from app.api.services import jobs as service

router = APIRouter(tags=["jobs"])


@router.get("/jobs/{job_id}")
async def get_job(job_id: int, user: UserDep, session: SessionDep) -> JobOut:
    return await service.get_job(session, user, job_id)
