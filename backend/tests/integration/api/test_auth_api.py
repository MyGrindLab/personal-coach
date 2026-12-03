"""initData auth on real routes: 401 / 403 not_allowed / 403 start_bot_first, e2e provisioning."""

from __future__ import annotations

import time

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import config
from app.db.models import Allowlist, Language, User
from tests.initdata_signer import auth_header, sign_init_data
from tests.integration.api.conftest import ALLOWED_ID, error_code, make_user

PROTECTED = [
    ("GET", "/api/v1/me"),
    ("PATCH", "/api/v1/me/settings"),
    ("PUT", "/api/v1/credentials/openai"),
    ("DELETE", "/api/v1/credentials/openai"),
    ("PUT", "/api/v1/credentials/garmin"),
    ("DELETE", "/api/v1/credentials/garmin"),
    ("POST", "/api/v1/sync"),
    ("POST", "/api/v1/uploads"),
    ("GET", "/api/v1/jobs/1"),
    ("GET", "/api/v1/profile"),
    ("PATCH", "/api/v1/profile"),
    ("GET", "/api/v1/health/constraints"),
    ("PATCH", "/api/v1/health/constraints/1"),
    ("GET", "/api/v1/goals/active"),
    ("GET", "/api/v1/plan/sessions?from=2026-12-01&to=2026-12-07"),
    ("GET", "/api/v1/metrics/daily?from=2026-12-01&to=2026-12-07"),
    ("GET", "/api/v1/metrics/weekly-load"),
    ("GET", "/api/v1/activities"),
    ("GET", "/api/v1/readiness/today"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
async def test_every_route_requires_initdata(
    client: httpx.AsyncClient, user: User, method: str, path: str
) -> None:
    response = await client.request(method, path)
    assert response.status_code == 401
    assert error_code(response) == "unauthorized"
    assert response.headers["WWW-Authenticate"] == "tma"


async def test_valid_initdata_is_accepted(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    response = await client.get("/api/v1/me", headers=auth)
    assert response.status_code == 200
    assert response.json()["user"]["telegram_id"] == ALLOWED_ID


@pytest.mark.parametrize(
    "header",
    [
        {"Authorization": "Bearer abc"},
        {"Authorization": "tma garbage"},
        auth_header(ALLOWED_ID, bot_token="999:other-bot"),
        auth_header(ALLOWED_ID, auth_date=int(time.time()) - 86401),
    ],
    ids=["wrong-scheme", "garbage", "other-bot-token", "expired"],
)
async def test_bad_initdata_is_unauthorized(
    client: httpx.AsyncClient, user: User, header: dict[str, str]
) -> None:
    response = await client.get("/api/v1/me", headers=header)
    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


async def test_max_age_comes_from_settings(
    client: httpx.AsyncClient, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INITDATA_MAX_AGE_S", "60")
    config.get_settings.cache_clear()
    response = await client.get(
        "/api/v1/me", headers=auth_header(ALLOWED_ID, auth_date=int(time.time()) - 120)
    )
    assert response.status_code == 401


async def test_tampered_user_is_unauthorized(client: httpx.AsyncClient, user: User) -> None:
    raw = sign_init_data({"id": 4242, "first_name": "x"})
    tampered = raw.replace("4242", str(ALLOWED_ID))
    response = await client.get("/api/v1/me", headers={"Authorization": f"tma {tampered}"})
    assert response.status_code == 401


async def test_not_allowlisted_is_forbidden(client: httpx.AsyncClient, db: AsyncSession) -> None:
    await make_user(db, 4242)  # even with a users row
    response = await client.get("/api/v1/me", headers=auth_header(4242))
    assert response.status_code == 403
    assert error_code(response) == "not_allowed"


async def test_allowlist_row_admits_user(client: httpx.AsyncClient, db: AsyncSession) -> None:
    db.add(Allowlist(telegram_id=4243))
    await make_user(db, 4243)
    response = await client.get("/api/v1/me", headers=auth_header(4243))
    assert response.status_code == 200


async def test_admin_from_env_is_allowed(client: httpx.AsyncClient, db: AsyncSession) -> None:
    await make_user(db, 1000)
    assert (await client.get("/api/v1/me", headers=auth_header(1000))).status_code == 200


async def test_allowed_without_user_row_must_start_bot(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/me", headers=auth_header(1002))
    assert response.status_code == 403
    assert error_code(response) == "start_bot_first"


async def test_e2e_provisions_user_row(
    client: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "e2e")
    config.get_settings.cache_clear()
    header = {
        "Authorization": "tma "
        + sign_init_data({"id": 1002, "first_name": "E2E", "language_code": "ru-RU"})
    }
    response = await client.get("/api/v1/me", headers=header)
    assert response.status_code == 200
    assert response.json()["user"]["language"] == "ru"
    row = await db.scalar(select(User).where(User.telegram_id == 1002))
    assert row is not None
    assert row.language is Language.RU
    # second request reuses the row
    assert (await client.get("/api/v1/me", headers=header)).status_code == 200


async def test_e2e_still_enforces_allowlist(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "e2e")
    config.get_settings.cache_clear()
    response = await client.get("/api/v1/me", headers=auth_header(4244))
    assert error_code(response) == "not_allowed"


async def test_unknown_route_uses_error_shape(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/nope")
    assert response.status_code == 404
    assert error_code(response) == "not_found"
