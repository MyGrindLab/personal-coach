from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import SessionDep, UserDep
from app.api.schemas import UploadAccepted
from app.api.services import uploads as service

router = APIRouter(tags=["uploads"])


@router.post("/uploads", status_code=202)
async def post_upload(request: Request, user: UserDep, session: SessionDep) -> UploadAccepted:
    """multipart/form-data with one `file` part (streamed; see services/uploads.py)."""
    return await service.accept_upload(session, user, request)
