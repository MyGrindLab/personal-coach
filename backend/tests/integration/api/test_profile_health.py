"""/profile and /health/constraints."""

from __future__ import annotations

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ConstraintKind,
    ConstraintSource,
    HealthConstraint,
    Job,
    JobKind,
    Profile,
    User,
)
from tests.integration.api.conftest import error_code, make_user

EMPTY_HEALTH = {"injuries": None, "health_issues": None, "medications": None, "preferences": None}


async def _extract_jobs(db: AsyncSession, user: User) -> list[Job]:
    return list(
        await db.scalars(
            select(Job).where(Job.user_id == user.id, Job.kind == JobKind.CONSTRAINTS_EXTRACT)
        )
    )


async def test_empty_profile(client: httpx.AsyncClient, user: User, auth: dict[str, str]) -> None:
    response = await client.get("/api/v1/profile", headers=auth)
    assert response.status_code == 200
    assert response.json() == {"data": {}, "health": EMPTY_HEALTH, "skipped": []}


async def test_existing_profile_is_returned(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    db.add(
        Profile(
            user_id=user.id,
            data={"age": 35, "sports": ["running"], "skipped": ["weight_kg"]},
            health_enc={"injuries": "left knee ACL 2019"},
        )
    )
    await db.flush()
    body = (await client.get("/api/v1/profile", headers=auth)).json()
    assert body["data"] == {"age": 35, "sports": ["running"]}
    assert body["skipped"] == ["weight_kg"]
    assert body["health"] == {**EMPTY_HEALTH, "injuries": "left knee ACL 2019"}


async def test_patch_profile_merges_and_encrypts_health(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    db.add(Profile(user_id=user.id, data={"age": 35, "location": "Riga"}))
    await db.flush()
    response = await client.patch(
        "/api/v1/profile",
        headers=auth,
        json={
            "data": {"age": 36, "weekly_volume": {"hours": 5, "km": 30}},
            "health": {"injuries": "plantar fasciitis"},
            "skipped": ["equipment"],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["data"] == {
        "age": 36,
        "location": "Riga",
        "weekly_volume": {"hours": 5.0, "km": 30.0},
    }
    assert body["skipped"] == ["equipment"]
    assert body["health"]["injuries"] == "plantar fasciitis"

    raw = await db.scalar(
        text("SELECT health_enc FROM profiles WHERE user_id = :u"), {"u": user.id}
    )
    assert raw is not None
    assert "plantar" not in raw
    [job] = await _extract_jobs(db, user)
    assert job.payload == {"source": "profile"}


async def test_profile_without_health_change_enqueues_nothing(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    await client.patch("/api/v1/profile", headers=auth, json={"data": {"age": 40}})
    await client.patch("/api/v1/profile", headers=auth, json={"health": {"medications": "none"}})
    await client.patch("/api/v1/profile", headers=auth, json={"health": {"medications": "none"}})
    assert len(await _extract_jobs(db, user)) == 1


async def test_patch_profile_validation(
    client: httpx.AsyncClient, user: User, auth: dict[str, str]
) -> None:
    response = await client.patch(
        "/api/v1/profile",
        headers=auth,
        json={"data": {"age": 3, "favourite_colour": "red"}, "health": {"injuries": "x" * 2001}},
    )
    assert response.status_code == 422
    fields = response.json()["error"]["fields"]
    assert {"data.age", "data.favourite_colour", "health.injuries"} <= set(fields)


async def _constraint(db: AsyncSession, user: User, **kw: object) -> HealthConstraint:
    row = HealthConstraint(
        user_id=user.id,
        kind=kw.pop("kind", ConstraintKind.MAX_HR_ZONE),
        value=kw.pop("value", {"zone": 2}),
        description_enc=kw.pop("description_enc", "HR zone 2 max (cardiology note)"),
        source=kw.pop("source", ConstraintSource.DOCUMENT),
        **kw,
    )
    db.add(row)
    await db.flush()
    return row


async def test_list_and_toggle_constraints(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    row = await _constraint(db, user)
    await _constraint(
        db, user, kind=ConstraintKind.NO_IMPACT, value={}, description_enc=None, active=False
    )
    listed = (await client.get("/api/v1/health/constraints", headers=auth)).json()
    assert listed[0] == {
        "id": row.id,
        "kind": "max_hr_zone",
        "value": {"zone": 2},
        "description": "HR zone 2 max (cardiology note)",
        "source": "document",
        "active": True,
    }
    assert listed[1]["description"] == ""
    assert listed[1]["active"] is False

    response = await client.patch(
        f"/api/v1/health/constraints/{row.id}", headers=auth, json={"active": False}
    )
    assert response.status_code == 200
    assert response.json()["active"] is False
    await db.refresh(row)
    assert row.active is False


async def test_toggle_validation_and_ownership(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str]
) -> None:
    other = await make_user(db, 1002)
    foreign = await _constraint(db, other)
    response = await client.patch(
        f"/api/v1/health/constraints/{foreign.id}", headers=auth, json={"active": False}
    )
    assert response.status_code == 404
    assert error_code(response) == "not_found"

    mine = await _constraint(db, user)
    for bad in ({"active": "no"}, {}, {"active": None}):
        response = await client.patch(
            f"/api/v1/health/constraints/{mine.id}", headers=auth, json=bad
        )
        assert response.status_code == 422
        assert "active" in response.json()["error"]["fields"]
