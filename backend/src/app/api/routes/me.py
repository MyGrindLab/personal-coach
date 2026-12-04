from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.deps import SessionDep, UserDep
from app.api.schemas import Me, ResetRequest, SettingsPatch
from app.api.services import me as service

router = APIRouter(tags=["me"])


@router.get("/me")
async def get_me(user: UserDep, session: SessionDep) -> Me:
    return await service.build_me(session, user)


@router.patch("/me/settings")
async def patch_settings(patch: SettingsPatch, user: UserDep, session: SessionDep) -> Me:
    return await service.update_settings(session, user, patch)


@router.post(
    "/me/reset",
    response_model=Me,
    responses={204: {"description": "scope=delete_all: everything was deleted"}},
)
async def post_reset(request: ResetRequest, user: UserDep, session: SessionDep) -> Me | Response:
    me = await service.reset(session, user, request.scope)
    return Response(status_code=204) if me is None else me
