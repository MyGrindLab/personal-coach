"""Store OpenAI / Garmin keys after validating them through the provider seams.

A key is only stored when the provider accepts it. Responses carry `last4`, never the key.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import ApiError, ErrorCode, validation_error
from app.api.schemas import (
    JobAccepted,
    PutGarminRequest,
    PutGarminResponse,
    PutOpenAIRequest,
    PutOpenAIResponse,
)
from app.api.services.me import garmin_status, user_today
from app.crypto import last4
from app.db.models import (
    Credential,
    CredentialStatus,
    JobKind,
    OnboardingState,
    Provider,
    User,
)
from app.garmin import factory as garmin_factory
from app.garmin.base import GarminAuthError, GarminError, GarminToken
from app.jobs import queue
from app.llm import factory as llm_factory
from app.llm.base import LLMAuthError, LLMError, LLMNotConfigured, LLMQuotaError
from app.logging import get_logger

log = get_logger(__name__)

GARMIN_BACKFILL_DAYS = 28


async def _upsert(
    session: AsyncSession,
    user_id: int,
    provider: Provider,
    *,
    secret: str,
    meta: dict[str, Any],
    token: GarminToken | None = None,
) -> Credential:
    credential = await session.get(Credential, (user_id, provider))
    if credential is None:
        credential = Credential(user_id=user_id, provider=provider)
        session.add(credential)
    credential.secret_enc = secret
    credential.last4 = last4(secret)
    credential.status = CredentialStatus.VALID
    credential.meta = meta
    credential.last_error = None
    credential.bearer_enc = token.bearer if token else None
    credential.bearer_expires_at = token.expires_at if token else None
    await session.flush()
    return credential


async def put_openai(
    session: AsyncSession, user: User, request: PutOpenAIRequest
) -> PutOpenAIResponse:
    try:
        client = llm_factory.build(request.api_key, request.model)
    except LLMNotConfigured:
        raise validation_error(
            "no model configured on the server; pass `model`", model="required"
        ) from None
    try:
        await client.validate_key()
    except LLMAuthError:
        raise ApiError(ErrorCode.INVALID_KEY, "OpenAI rejected the key") from None
    except LLMQuotaError:
        raise ApiError(ErrorCode.INVALID_KEY, "the key has no quota (check billing)") from None
    except LLMError as exc:
        log.warning("api.openai_validate_failed", error_type=type(exc).__name__)
        raise ApiError(ErrorCode.UPSTREAM_UNAVAILABLE, "OpenAI is unavailable") from None

    meta: dict[str, Any] = {"model": request.model} if request.model else {}
    credential = await _upsert(session, user.id, Provider.OPENAI, secret=request.api_key, meta=meta)
    if user.onboarding_state is OnboardingState.NEW:
        # The worker moves the user to `chatting` and says so in the bot (design 5.1).
        await queue.enqueue_unique(session, JobKind.ONBOARDING_ADVANCE, user_id=user.id)
    await session.commit()
    return PutOpenAIResponse(last4=credential.last4, model=request.model)


async def put_garmin(
    session: AsyncSession, user: User, request: PutGarminRequest
) -> PutGarminResponse:
    if request.key_expires_at < user_today(user):
        raise validation_error("the key has already expired", key_expires_at="in the past")
    client = garmin_factory.build(request.api_key)
    try:
        token = await client.exchange_token(request.api_key)
    except GarminAuthError:
        raise ApiError(ErrorCode.INVALID_KEY, "Garmin rejected the key") from None
    except GarminError as exc:
        log.warning("api.garmin_exchange_failed", error_type=type(exc).__name__)
        raise ApiError(ErrorCode.UPSTREAM_UNAVAILABLE, "Garmin is unavailable") from None

    credential = await _upsert(
        session,
        user.id,
        Provider.GARMIN,
        secret=request.api_key,
        meta={"key_expires_at": request.key_expires_at.isoformat()},
        token=token,
    )
    await queue.enqueue(
        session,
        JobKind.GARMIN_SYNC,
        user_id=user.id,
        payload={"backfill_days": GARMIN_BACKFILL_DAYS},
    )
    await session.commit()
    return PutGarminResponse(last4=credential.last4, key_expires_at=request.key_expires_at)


async def delete_credential(session: AsyncSession, user: User, provider: Provider) -> None:
    """Idempotent: deleting a missing credential is not an error."""
    await session.execute(
        delete(Credential).where(Credential.user_id == user.id, Credential.provider == provider)
    )
    await session.commit()


async def request_sync(session: AsyncSession, user: User) -> JobAccepted:
    """Enqueue (or reuse a queued/running) `garmin_sync`. 409 without a usable key."""
    credential = await session.get(Credential, (user.id, Provider.GARMIN))
    if garmin_status(credential, user_today(user)) != "valid":
        raise ApiError(ErrorCode.GARMIN_NOT_CONNECTED, "connect a valid Garmin key first")
    job = await queue.enqueue_unique(session, JobKind.GARMIN_SYNC, user_id=user.id)
    await session.commit()
    return JobAccepted(job_id=job.id)
