"""DB-backed seams: per-user LLM factory and the /healthz endpoint."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import config
from app.api.main import create_app
from app.db import session as db_session
from app.db.models import Credential, CredentialStatus, Provider, User
from app.llm import factory as llm_factory
from app.llm.base import LLMNotConfigured
from app.llm.fake import FakeLLM


async def _user_with_openai(
    db: AsyncSession, status: CredentialStatus, meta: dict[str, str]
) -> User:
    user = User(telegram_id=7001)
    db.add(user)
    await db.flush()
    db.add(
        Credential(
            user_id=user.id,
            provider=Provider.OPENAI,
            secret_enc="sk-user-key-9999",
            last4="9999",
            status=status,
            meta=meta,
        )
    )
    await db.flush()
    return user


async def test_for_user_builds_with_decrypted_key_and_user_model(db: AsyncSession) -> None:
    user = await _user_with_openai(db, CredentialStatus.VALID, {"model": "user-model"})
    seen: list[tuple[str, str]] = []
    fake = FakeLLM()

    def builder(api_key: str, model: str) -> FakeLLM:
        seen.append((api_key, model))
        return fake

    with llm_factory.override(builder):
        assert await llm_factory.for_user(db, user.id) is fake
    assert seen == [("sk-user-key-9999", "user-model")]


async def test_for_user_falls_back_to_env_model(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await _user_with_openai(db, CredentialStatus.VALID, {})
    assert await llm_factory.for_user(db, user.id) is fake_llm


@pytest.mark.parametrize("status", [CredentialStatus.INVALID, CredentialStatus.EXPIRED])
async def test_for_user_rejects_unusable_key(
    db: AsyncSession, fake_llm: FakeLLM, status: CredentialStatus
) -> None:
    user = await _user_with_openai(db, status, {})
    with pytest.raises(LLMNotConfigured):
        await llm_factory.for_user(db, user.id)


async def test_for_user_without_key(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = User(telegram_id=7002)
    db.add(user)
    await db.flush()
    with pytest.raises(LLMNotConfigured):
        await llm_factory.for_user(db, user.id)


@pytest.mark.usefixtures("app_engine")
@pytest.mark.parametrize("path", ["/api/v1/healthz", "/healthz"])
async def test_healthz(path: str) -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
        response = await client.get(path)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.usefixtures("app_engine")
async def test_healthz_reports_db_down(monkeypatch: pytest.MonkeyPatch) -> None:
    await db_session.dispose_engine()
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://coach:wrong@postgres:5432/nope_test")
    config.get_settings.cache_clear()
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
        response = await client.get("/api/v1/healthz")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "db_unavailable"
