"""Secrets are never returned or logged: only `last4`, ciphertext at rest, redacted logs."""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.main import create_app
from app.db.models import User
from app.garmin.base import GarminAuthError
from app.garmin.fake import FakeGarmin
from app.llm.fake import FakeLLM
from app.logging import configure_logging
from tests.integration.api.conftest import error_code

OPENAI_KEY = "sk-proj-SECRETSECRET-abcd1234"
GARMIN_KEY = "garmin-SECRETSECRET-wxyz9876"
EXPIRES = (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=60)).isoformat()


@pytest.fixture
def _json_logs() -> Iterator[None]:
    configure_logging("INFO")
    yield
    structlog.reset_defaults()
    logging.basicConfig(force=True)


async def _connect_both(client: httpx.AsyncClient, auth: dict[str, str]) -> list[httpx.Response]:
    return [
        await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY}),
        await client.put(
            "/api/v1/credentials/garmin",
            headers=auth,
            json={"api_key": GARMIN_KEY, "key_expires_at": EXPIRES},
        ),
    ]


async def test_responses_contain_only_last4(
    client: httpx.AsyncClient,
    user: User,
    auth: dict[str, str],
    fake_llm: FakeLLM,
    fake_garmin: FakeGarmin,
) -> None:
    responses = await _connect_both(client, auth)
    responses.append(await client.get("/api/v1/me", headers=auth))
    for response in responses:
        assert response.status_code == 200
        for secret in (OPENAI_KEY, GARMIN_KEY, "SECRETSECRET"):
            assert secret not in response.text
    assert responses[0].json()["last4"] == "1234"
    assert responses[1].json()["last4"] == "9876"
    me = responses[2].json()["connections"]
    assert me["openai"]["last4"] == "1234"
    assert me["garmin"]["last4"] == "9876"
    # no field anywhere is named like a secret
    assert not [k for k in _all_keys(responses[2].json()) if "key" in k and k != "key_expires_at"]


def _all_keys(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _all_keys(v)
    elif isinstance(node, list):
        for item in node:
            yield from _all_keys(item)


async def test_secrets_and_bearer_are_ciphertext_in_the_database(
    client: httpx.AsyncClient,
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    fake_llm: FakeLLM,
    fake_garmin: FakeGarmin,
) -> None:
    await _connect_both(client, auth)
    rows = (
        await db.execute(
            text(
                "SELECT secret_enc, bearer_enc, meta::text, coalesce(last_error, '') "
                "FROM credentials WHERE user_id = :u"
            ),
            {"u": user.id},
        )
    ).all()
    assert len(rows) == 2
    blob = " ".join(str(c) for row in rows for c in row)
    assert "SECRETSECRET" not in blob
    garmin = next(r for r in rows if r[1])
    assert garmin[1].startswith("gAAAA")  # Fernet token, not the bearer itself


async def test_validation_and_rejection_errors_never_echo_the_key(
    client: httpx.AsyncClient,
    user: User,
    auth: dict[str, str],
    fake_llm: FakeLLM,
    fake_garmin: FakeGarmin,
) -> None:
    too_short = "sk-S3"
    r = await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": too_short})
    assert r.status_code == 422
    assert too_short not in r.text

    fake_llm.key_valid = False
    r = await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY})
    assert r.status_code == 422
    assert error_code(r) == "invalid_key"
    assert OPENAI_KEY not in r.text

    fake_garmin.errors["exchange_token"] = GarminAuthError("bad")
    r = await client.put(
        "/api/v1/credentials/garmin",
        headers=auth,
        json={"api_key": GARMIN_KEY, "key_expires_at": "2020-01-01"},
    )
    assert r.status_code == 422
    assert GARMIN_KEY not in r.text
    r = await client.put(
        "/api/v1/credentials/garmin",
        headers=auth,
        json={"api_key": GARMIN_KEY, "key_expires_at": EXPIRES},
    )
    assert r.status_code == 422
    assert GARMIN_KEY not in r.text


@pytest.mark.usefixtures("_json_logs")
async def test_logs_never_contain_keys_on_success_and_rejection(
    client: httpx.AsyncClient,
    user: User,
    auth: dict[str, str],
    fake_llm: FakeLLM,
    fake_garmin: FakeGarmin,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY})
    fake_llm.key_valid = False
    await client.put("/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY})
    fake_garmin.errors["exchange_token"] = GarminAuthError("rejected")
    await client.put(
        "/api/v1/credentials/garmin",
        headers=auth,
        json={"api_key": GARMIN_KEY, "key_expires_at": EXPIRES},
    )
    # a rejected request with a bad token must not log the initData either
    await client.get("/api/v1/me", headers={"Authorization": "tma auth_date=1&hash=deadbeef"})
    out = capsys.readouterr().out
    for secret in (OPENAI_KEY, GARMIN_KEY, "SECRETSECRET", "deadbeef"):
        assert secret not in out


@pytest.mark.xfail(
    strict=True,
    reason="BUG T10-1: logging.format_exc_info renders the traceback (with the exception "
    "message) into the unredacted `exception` key. Remove this mark when fixed.",
)
@pytest.mark.usefixtures("_json_logs")
async def test_unexpected_exception_traceback_does_not_leak_the_key(
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    fake_llm: FakeLLM,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Library exceptions often quote the credential (e.g. `Incorrect API key: sk-...`)."""

    async def boom() -> None:
        raise RuntimeError(f"provider said: invalid key {OPENAI_KEY}")

    fake_llm.validate_key = boom  # type: ignore[method-assign]
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_session] = _session
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as http:
        response = await http.put(
            "/api/v1/credentials/openai", headers=auth, json={"api_key": OPENAI_KEY}
        )
    assert response.status_code == 500
    assert OPENAI_KEY not in response.text
    out = capsys.readouterr().out
    assert "api.unhandled_error" in out  # the test is not vacuous
    assert OPENAI_KEY not in out
    for line in out.splitlines():
        if line.startswith("{"):
            assert "SECRETSECRET" not in json.dumps(json.loads(line))


async def test_auth_failure_response_does_not_echo_initdata(
    client: httpx.AsyncClient, user: User
) -> None:
    raw = "auth_date=1&query_id=SECRETSECRET&hash=00"
    r = await client.get("/api/v1/me", headers={"Authorization": f"tma {raw}"})
    assert r.status_code == 401
    assert "SECRETSECRET" not in r.text
    assert "SECRETSECRET" not in str(dict(r.headers))
