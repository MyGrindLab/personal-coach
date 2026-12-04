from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.api.schemas import ProfileOut, ProfilePatch
from app.api.services import profile as service

router = APIRouter(tags=["profile"])


@router.get("/profile")
async def get_profile(user: UserDep, session: SessionDep) -> ProfileOut:
    return await service.get_profile(session, user)


@router.patch("/profile")
async def patch_profile(patch: ProfilePatch, user: UserDep, session: SessionDep) -> ProfileOut:
    return await service.update_profile(session, user, patch)
