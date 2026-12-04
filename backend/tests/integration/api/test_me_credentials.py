"""/me, /me/settings, /credentials/*, /sync, /jobs."""

from __future__ import annotations

import datetime as dt
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Credential,
    CredentialStatus,
    Job,
    JobKind,
    JobStatus,
    OnboardingState,
    Provider,
    SyncState,
    User,
)
from app.garmin.base import GarminAuthError, GarminRateLimited, GarminUnavailable
from app.garmin.fake import FakeGarmin
from app.llm import factory as llm_factory
from app.llm.base import LLMAuthError, LLMError, LLMQuotaError, LLMUnavailable
from app.llm.fake import FakeLLM
from tests.initdata_signer import auth_header
from tests.integration.api.conftest import error_code, make_user

OPENAI_KEY = "sk-test-openai-key-1234"
GARMIN_KEY = "garmin-personal-key-5678"


def _future(days: int = 90) -> str:
    return (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=days)).isoformat()


async def _jobs(db: AsyncSession, user: User, kind: str) -> list[Job]:
    return list(
        await db.scalars(
            select(Job).where(Job.user_id == user.id, Job.kind == kind).order_by(Job.id)
        )
    )


# --- /me ---------------------------------------------------------------------------


async def test_me_defaults(client: httpx.AsyncClient, user: User, auth: dict[str, str]) -> None:
    response = await client.get("/api/v1/me", headers=auth)
    assert response.status_code == 200
    assert response.json() == {
        "user": {
            "telegram_id": 1001,
            "first_name": "Test",
            "language": "en",
            "timezone": "UTC",
            "morning_time": "07:00",
            "weekly_summary_enabled": True,
            "weekly_summary_time": "19:00",
            "onboarding_state": "new",
            "training_hold": False,
        },
        "connections": {
            "openai": {"status": "missing", "last4": None, "model": None},
            "garmin": {
                "status": "missing",
                "last4": None,
                "key_expires_at": None,
                "days_left": None,
                "last_sync_at": None,
                "last_error": None,
            },
        },
    }


async def test_patch_settings(client: httpx.AsyncClient, user: User, auth: dict[str, str]) -> None:
    response = await client.patch(
        "/api/v1/me/settings",
        headers=auth,
        json={
            "language": "ru",
            "timezone": "Europe/Moscow",
            "morning_time": "06:30",
            "weekly_summary_enabled": False,
            "weekly_summary_time": "20:15",
        },
    )
    assert response.status_code == 200
    body = response.json()["user"]
    assert body["language"] == "ru"
    assert body["timezone"] == "Europe/Moscow"
    assert body["morning_time"] == "06:30"
    assert body["weekly_summary_enabled"] is False
    assert body["weekly_summary_time"] == "20:15"
    assert user.morning_time == dt.time(6, 30)


async def test_partial_settings_keep_other_fields(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    response = await client.patch("/api/v1/me/settings", headers=auth, json={"language": "ru"})
    assert response.json()["user"]["timezone"] == "UTC"
    assert response.json()["user"]["language"] == "ru"


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"timezone": "Mars/Olympus"}, "timezone"),
        ({"timezone": "../etc/passwd"}, "timezone"),
        ({"morning_time": "7:00"}, "morning_time"),
        ({"morning_time": "24:00"}, "morning_time"),
        ({"weekly_summary_time": "19:00:00"}, "weekly_summary_time"),
        ({"language": "de"}, "language"),
        ({"language": None}, "language"),
        ({"weekly_summary_enabled": "yes"}, "weekly_summary_enabled"),
        ({"is_admin": True}, "is_admin"),
    ],
)
async def test_invalid_settings(
    client: httpx.AsyncClient,
    user: User,
    auth: dict[str, str],
    payload: dict[str, Any],
    field: str,
) -> None:
    response = await client.patch("/api/v1/me/settings", headers=auth, json=payload)
    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert field in response.json()["error"]["fields"]
    assert user.is_admin is False


# --- OpenAI ----------------------------------------------------------------------------


async def test_put_openai_validates_and_stores_encrypted(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str], fake_llm: FakeLLM
) -> None:
    response = await client.put(
        "/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY, "model": "gpt-x"}
    )
    assert response.status_code == 200
    assert response.json() == {"status": "valid", "last4": "1234", "model": "gpt-x"}
    assert OPENAI_KEY not in response.text
    assert [c.method for c in fake_llm.calls] == ["validate_key"]

    raw = await db.scalar(
        text("SELECT secret_enc FROM credentials WHERE user_id = :u AND provider = 'openai'"),
        {"u": user.id},
    )
    assert raw is not None
    assert OPENAI_KEY not in raw

    me = (await client.get("/api/v1/me", headers=auth)).json()
    assert me["connections"]["openai"] == {"status": "valid", "last4": "1234", "model": "gpt-x"}
    assert OPENAI_KEY not in str(me)


async def test_put_openai_without_model_uses_server_default(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], fake_llm: FakeLLM
) -> None:
    response = await client.put(
        "/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY}
    )
    assert response.json()["model"] is None


async def test_put_openai_needs_a_model_when_server_has_none(
    client: httpx.AsyncClient,
    user: User,
    auth: dict[str, str],
    fake_llm: FakeLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import config

    monkeypatch.delenv("OPENAI_MODEL")
    config.get_settings.cache_clear()
    response = await client.put(
        "/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY}
    )
    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {"model": "required"}


class _Failing:
    def __init__(self, error: LLMError) -> None:
        self.error = error

    async def validate_key(self) -> None:
        raise self.error


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (LLMAuthError("x"), 422, "invalid_key"),
        (LLMQuotaError("x"), 422, "invalid_key"),
        (LLMUnavailable("x"), 502, "upstream_unavailable"),
    ],
)
async def test_put_openai_rejections_store_nothing(
    client: httpx.AsyncClient,
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    error: LLMError,
    status: int,
    code: str,
) -> None:
    with llm_factory.override(lambda _key, _model: _Failing(error)):
        response = await client.put(
            "/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY}
        )
    assert response.status_code == status
    assert error_code(response) == code
    assert await db.get(Credential, (user.id, Provider.OPENAI)) is None


async def test_put_openai_rejects_short_key(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], fake_llm: FakeLLM
) -> None:
    response = await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": "x"})
    assert response.status_code == 422
    assert "api_key" in response.json()["error"]["fields"]
    assert "x" not in response.json()["error"]["fields"]["api_key"].split()


async def test_openai_key_advances_a_new_user(
    client: httpx.AsyncClient, db: AsyncSession, auth: dict[str, str], fake_llm: FakeLLM
) -> None:
    user = await make_user(db, 1001, onboarding_state=OnboardingState.NEW)
    for _ in range(2):
        await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY})
    assert len(await _jobs(db, user, JobKind.ONBOARDING_ADVANCE)) == 1


async def test_openai_key_for_a_chatting_user_does_not_advance(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str], fake_llm: FakeLLM
) -> None:
    user.onboarding_state = OnboardingState.CHATTING
    await db.flush()
    await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY})
    assert await _jobs(db, user, JobKind.ONBOARDING_ADVANCE) == []


async def test_delete_openai_is_idempotent(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str], fake_llm: FakeLLM
) -> None:
    await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY})
    for _ in range(2):
        response = await client.delete("/api/v1/credentials/openai", headers=auth)
        assert response.status_code == 204
    user_id = user.id
    db.expire_all()
    assert await db.get(Credential, (user_id, Provider.OPENAI)) is None


# --- Garmin ------------------------------------------------------------------------------


async def test_put_garmin_exchanges_token_and_enqueues_backfill(
    client: httpx.AsyncClient,
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    fake_garmin: FakeGarmin,
) -> None:
    expires = _future(90)
    response = await client.put(
        "/api/v1/credentials/garmin",
        headers=auth,
        json={"api_key": GARMIN_KEY, "key_expires_at": expires},
    )
    assert response.status_code == 200
    assert response.json() == {"status": "valid", "last4": "5678", "key_expires_at": expires}
    assert fake_garmin.called("exchange_token") == [()]

    credential = await db.get(Credential, (user.id, Provider.GARMIN))
    assert credential is not None
    assert credential.bearer_enc is not None
    assert credential.meta == {"key_expires_at": expires}
    [job] = await _jobs(db, user, JobKind.GARMIN_SYNC)
    assert job.payload == {"backfill_days": 28}

    garmin = (await client.get("/api/v1/me", headers=auth)).json()["connections"]["garmin"]
    assert garmin["status"] == "valid"
    assert garmin["days_left"] == 90
    assert garmin["key_expires_at"] == expires


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (GarminAuthError("x"), 422, "invalid_key"),
        (GarminUnavailable("x"), 502, "upstream_unavailable"),
        (GarminRateLimited(), 502, "upstream_unavailable"),
    ],
)
async def test_put_garmin_rejections(
    client: httpx.AsyncClient,
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    fake_garmin: FakeGarmin,
    error: Exception,
    status: int,
    code: str,
) -> None:
    fake_garmin.errors["exchange_token"] = error
    response = await client.put(
        "/api/v1/credentials/garmin",
        headers=auth,
        json={"api_key": GARMIN_KEY, "key_expires_at": _future()},
    )
    assert response.status_code == status
    assert error_code(response) == code
    assert await db.get(Credential, (user.id, Provider.GARMIN)) is None
    assert await _jobs(db, user, JobKind.GARMIN_SYNC) == []


@pytest.mark.parametrize("expires", ["2020-01-01", "not-a-date", "2026-13-01"])
async def test_put_garmin_bad_expiry(
    client: httpx.AsyncClient,
    user: User,
    auth: dict[str, str],
    fake_garmin: FakeGarmin,
    expires: str,
) -> None:
    response = await client.put(
        "/api/v1/credentials/garmin",
        headers=auth,
        json={"api_key": GARMIN_KEY, "key_expires_at": expires},
    )
    assert response.status_code == 422
    assert "key_expires_at" in response.json()["error"]["fields"]
    assert fake_garmin.calls == []


async def _garmin(db: AsyncSession, user: User, **fields: Any) -> Credential:
    row = Credential(
        user_id=user.id,
        provider=Provider.GARMIN,
        secret_enc=GARMIN_KEY,
        last4="5678",
        meta=fields.pop("meta", {"key_expires_at": _future(10)}),
        **fields,
    )
    db.add(row)
    await db.flush()
    return row


async def test_me_reports_expired_and_invalid_garmin(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    credential = await _garmin(db, user, meta={"key_expires_at": "2020-01-01"})
    db.add(
        SyncState(
            user_id=user.id,
            last_sync_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            last_error="rate limited",
        )
    )
    await db.flush()
    garmin = (await client.get("/api/v1/me", headers=auth)).json()["connections"]["garmin"]
    assert garmin["status"] == "expired"
    assert garmin["days_left"] < 0
    assert garmin["last_sync_at"].startswith("2026-01-01T00:00:00")
    assert garmin["last_error"] == "rate limited"

    credential.status = CredentialStatus.INVALID
    await db.flush()
    garmin = (await client.get("/api/v1/me", headers=auth)).json()["connections"]["garmin"]
    assert garmin["status"] == "invalid"


async def test_delete_garmin(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    await _garmin(db, user)
    assert (await client.delete("/api/v1/credentials/garmin", headers=auth)).status_code == 204
    user_id = user.id
    db.expire_all()
    assert await db.get(Credential, (user_id, Provider.GARMIN)) is None


# --- /sync and /jobs ----------------------------------------------------------------------


async def test_sync_without_garmin_is_conflict(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    response = await client.post("/api/v1/sync", headers=auth)
    assert response.status_code == 409
    assert error_code(response) == "garmin_not_connected"


@pytest.mark.parametrize(
    "fields",
    [{"status": CredentialStatus.INVALID}, {"meta": {"key_expires_at": "2020-01-01"}}],
)
async def test_sync_with_unusable_garmin_is_conflict(
    client: httpx.AsyncClient,
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    fields: dict[str, Any],
) -> None:
    await _garmin(db, user, **fields)
    response = await client.post("/api/v1/sync", headers=auth)
    assert error_code(response) == "garmin_not_connected"


async def test_sync_enqueues_and_reuses_pending_job(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    await _garmin(db, user)
    first = await client.post("/api/v1/sync", headers=auth)
    second = await client.post("/api/v1/sync", headers=auth)
    assert first.status_code == 202
    assert first.json() == second.json()

    job_id = first.json()["job_id"]
    response = await client.get(f"/api/v1/jobs/{job_id}", headers=auth)
    assert response.status_code == 200
    assert response.json() == {
        "id": job_id,
        "kind": "garmin_sync",
        "status": "queued",
        "last_error": None,
    }

    job = await db.get(Job, job_id)
    assert job is not None
    job.status = JobStatus.DONE
    await db.flush()
    third = await client.post("/api/v1/sync", headers=auth)
    assert third.json()["job_id"] != job_id


async def test_jobs_of_other_users_are_not_found(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    other = await make_user(db, 1002)
    job = Job(kind=JobKind.GARMIN_SYNC, user_id=other.id, payload={})
    db.add(job)
    await db.flush()
    response = await client.get(f"/api/v1/jobs/{job.id}", headers=auth)
    assert response.status_code == 404
    assert error_code(response) == "not_found"
    assert (await client.get("/api/v1/jobs/999999999", headers=auth)).status_code == 404
    assert (
        await client.get(f"/api/v1/jobs/{job.id}", headers=auth_header(1002))
    ).status_code == 200
