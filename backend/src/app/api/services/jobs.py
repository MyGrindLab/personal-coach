"""`GET /jobs/{id}`: status of one of the user's jobs."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import not_found
from app.api.schemas import JobOut
from app.db.models import Job, User


async def get_job(session: AsyncSession, user: User, job_id: int) -> JobOut:
    job = await session.get(Job, job_id)
    if job is None or job.user_id != user.id:
        raise not_found("no such job")
    return JobOut(id=job.id, kind=job.kind, status=job.status, last_error=job.last_error)
