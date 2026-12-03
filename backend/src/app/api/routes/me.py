from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.api.schemas import Me, SettingsPatch
from app.api.services import me as service

router = APIRouter(tags=["me"])


@router.get("/me")
async def get_me(user: UserDep, session: SessionDep) -> Me:
    return await service.build_me(session, user)


@router.patch("/me/settings")
async def patch_settings(patch: SettingsPatch, user: UserDep, session: SessionDep) -> Me:
    return await service.update_settings(session, user, patch)
