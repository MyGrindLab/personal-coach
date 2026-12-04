from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.deps import SessionDep, UserDep
from app.api.schemas import PutGarminRequest, PutGarminResponse, PutOpenAIRequest, PutOpenAIResponse
from app.api.services import credentials as service
from app.db.models import Provider

router = APIRouter(prefix="/credentials", tags=["credentials"])


@router.put("/openai")
async def put_openai(
    body: PutOpenAIRequest, user: UserDep, session: SessionDep
) -> PutOpenAIResponse:
    return await service.put_openai(session, user, body)


@router.delete("/openai", status_code=204)
async def delete_openai(user: UserDep, session: SessionDep) -> Response:
    await service.delete_credential(session, user, Provider.OPENAI)
    return Response(status_code=204)


@router.put("/garmin")
async def put_garmin(
    body: PutGarminRequest, user: UserDep, session: SessionDep
) -> PutGarminResponse:
    return await service.put_garmin(session, user, body)


@router.delete("/garmin", status_code=204)
async def delete_garmin(user: UserDep, session: SessionDep) -> Response:
    await service.delete_credential(session, user, Provider.GARMIN)
    return Response(status_code=204)
