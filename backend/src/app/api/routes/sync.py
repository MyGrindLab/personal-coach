from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.api.schemas import JobAccepted
from app.api.services import credentials as service

router = APIRouter(tags=["sync"])


@router.post("/sync", status_code=202)
async def post_sync(user: UserDep, session: SessionDep) -> JobAccepted:
    return await service.request_sync(session, user)
