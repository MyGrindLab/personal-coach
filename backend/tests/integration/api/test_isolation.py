"""Per-user data isolation: user A can never read or modify user B's data through the API.

User B is seeded with distinctive marker values in every table the API exposes; every
endpoint is then called as user A (who has none, and who also has data of their own) and the
raw responses must not contain a single B marker. Mutating calls must leave B's rows alone.
"""

from __future__ import annotations

import datetime as dt

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Activity,
    ActivitySource,
    Checkin,
    ConstraintKind,
    ConstraintSource,
    Credential,
    CredentialStatus,
    DailyMetric,
    Goal,
    GoalStatus,
    HealthConstraint,
    Job,
    JobKind,
    JobStatus,
    Plan,
    PlanSession,
    PlanStatus,
    Profile,
    Provider,
    User,
)
from app.llm.fake import FakeLLM
from tests.initdata_signer import auth_header
from tests.integration.api.conftest import ALLOWED_ID

B_ID = 1002
TODAY = dt.datetime.now(dt.UTC).date()
MARK = "ZXQ-SECRET-MARKER"
B_KEY_LAST4 = "9f9f"

B_SESSION = {
    "date": TODAY.isoformat(),
    "sport": "running",
    "type": "easy",
    "title": f"{MARK} run",
    "duration_min": 40,
    "intensity": {"hr_zone": 2, "pace_min_km": None, "rpe": 4},
    "blocks": [],
    "why": MARK,
}


@pytest.fixture
async def user_b(db: AsyncSession) -> User:
    """User B with data in every API-visible table; each text carries MARK."""
    b = User(telegram_id=B_ID, first_name=MARK, timezone="Pacific/Kiritimati")
    db.add(b)
    await db.flush()
    plan = Plan(user_id=b.id, status=PlanStatus.ACTIVE, body={})
    db.add(plan)
    await db.flush()
    db.add_all(
        [
            Profile(
                user_id=b.id,
                data={"age": 77, "location": MARK},
                health_enc={"injuries": f"{MARK} knee"},
            ),
            HealthConstraint(
                user_id=b.id,
                kind=ConstraintKind.NO_TRAINING,
                value={},
                source=ConstraintSource.DOCUMENT,
                description_enc=f"{MARK} constraint",
            ),
            Goal(
                user_id=b.id,
                status=GoalStatus.ACTIVE,
                sport="running",
                description=f"{MARK} goal",
                target={},
                assessment={"realistic": True, "reason": MARK, "adjusted_target": None},
            ),
            PlanSession(plan_id=plan.id, user_id=b.id, date=TODAY, payload=B_SESSION),
            DailyMetric(user_id=b.id, date=TODAY, sleep_s=36000, hrv_avg=123.4, steps=987654),
            Activity(
                user_id=b.id,
                source=ActivitySource.UPLOAD,
                start_time=dt.datetime.now(dt.UTC) - dt.timedelta(hours=1),
                sport="swimming",
                duration_s=5432.0,
                distance_m=98765.0,
                avg_hr=199,
            ),
            Checkin(user_id=b.id, local_date=TODAY, text_enc=MARK, parsed={"fatigue": 10}),
            Credential(
                user_id=b.id,
                provider=Provider.OPENAI,
                secret_enc="sk-live-b-secret-key-" + B_KEY_LAST4,
                last4=B_KEY_LAST4,
                status=CredentialStatus.VALID,
                meta={"model": "b-model-xyz"},
            ),
            Credential(
                user_id=b.id,
                provider=Provider.GARMIN,
                secret_enc="garmin-b-secret",
                last4="b4b4",
                status=CredentialStatus.VALID,
                meta={"key_expires_at": "2031-01-01"},
            ),
        ]
    )
    await db.flush()
    return b


B_FRAGMENTS = [
    MARK,
    B_KEY_LAST4,
    "b-model-xyz",
    "b4b4",
    "987654",
    "123.4",
    "98765",
    "5432",
    "swimming",
    "2031-01-01",
    "sk-live-b",
]

READS = [
    "/api/v1/me",
    "/api/v1/profile",
    "/api/v1/health/constraints",
    "/api/v1/goals/active",
    f"/api/v1/plan/sessions?from={TODAY - dt.timedelta(days=3)}&to={TODAY + dt.timedelta(days=3)}",
    f"/api/v1/metrics/daily?from={TODAY - dt.timedelta(days=3)}&to={TODAY + dt.timedelta(days=3)}",
    "/api/v1/metrics/weekly-load",
    "/api/v1/activities",
    "/api/v1/readiness/today",
]


@pytest.fixture
async def user_a_with_data(db: AsyncSession, user: User) -> User:
    db.add_all(
        [
            DailyMetric(user_id=user.id, date=TODAY, steps=111),
            Activity(
                user_id=user.id,
                source=ActivitySource.UPLOAD,
                start_time=dt.datetime.now(dt.UTC) - dt.timedelta(hours=2),
                sport="cycling",
                duration_s=60.0,
            ),
        ]
    )
    await db.flush()
    return user


@pytest.mark.parametrize("path", READS)
async def test_reads_never_contain_another_users_data(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    user_a_with_data: User,
    user_b: User,
    path: str,
) -> None:
    response = await client.get(path, headers=auth)
    assert response.status_code in (200, 404), response.text
    for fragment in B_FRAGMENTS:
        assert fragment not in response.text, f"{path} leaked {fragment!r}"


async def test_b_sees_own_data_so_the_markers_are_meaningful(
    client: httpx.AsyncClient, user_b: User
) -> None:
    """Guard against a vacuous isolation test: B's own reads do contain the markers."""
    headers = auth_header(B_ID)
    for path in ("/api/v1/profile", "/api/v1/health/constraints", "/api/v1/goals/active"):
        assert MARK in (await client.get(path, headers=headers)).text, path
    assert "swimming" in (await client.get("/api/v1/activities", headers=headers)).text
    assert B_KEY_LAST4 in (await client.get("/api/v1/me", headers=headers)).text


async def test_a_cannot_touch_b_constraints_jobs_or_credentials(
    client: httpx.AsyncClient,
    db: AsyncSession,
    auth: dict[str, str],
    user_a_with_data: User,
    user_b: User,
    fake_llm: FakeLLM,
) -> None:
    constraint = await db.scalar(
        select(HealthConstraint).where(HealthConstraint.user_id == user_b.id)
    )
    assert constraint is not None
    job = Job(kind=JobKind.GARMIN_SYNC, user_id=user_b.id, payload={}, status=JobStatus.QUEUED)
    db.add(job)
    await db.flush()

    # modify B's constraint
    r = await client.patch(
        f"/api/v1/health/constraints/{constraint.id}", headers=auth, json={"active": False}
    )
    assert r.status_code == 404
    await db.refresh(constraint)
    assert constraint.active is True

    # read B's job
    assert (await client.get(f"/api/v1/jobs/{job.id}", headers=auth)).status_code == 404

    # A's own credential calls must not change B's credentials
    await client.put(
        "/api/v1/credentials/openai", headers=auth, json={"api_key": "sk-a-key-aaaa1111"}
    )
    await client.delete("/api/v1/credentials/openai", headers=auth)
    await client.delete("/api/v1/credentials/garmin", headers=auth)
    rows = list(await db.scalars(select(Credential).where(Credential.user_id == user_b.id)))
    assert {c.provider for c in rows} == {Provider.OPENAI, Provider.GARMIN}
    assert all(c.status is CredentialStatus.VALID for c in rows)
    assert {c.last4 for c in rows} == {B_KEY_LAST4, "b4b4"}

    # A's sync must not reuse (or enqueue on behalf of) B's pending job
    await client.post("/api/v1/sync", headers=auth)  # A has no garmin -> 409, never B's job id
    await db.refresh(job)
    assert job.status is JobStatus.QUEUED


async def test_a_writes_do_not_change_b(
    client: httpx.AsyncClient,
    db: AsyncSession,
    auth: dict[str, str],
    user_a_with_data: User,
    user_b: User,
) -> None:
    r1 = await client.patch("/api/v1/me/settings", headers=auth, json={"language": "ru"})
    assert r1.status_code == 200
    r2 = await client.patch(
        "/api/v1/profile",
        headers=auth,
        json={"data": {"age": 20}, "health": {"injuries": "A only"}},
    )
    assert r2.status_code == 200

    await db.refresh(user_b)
    assert str(user_b.language) != "ru"
    profile = await db.get(Profile, user_b.id)
    assert profile is not None
    await db.refresh(profile)
    assert profile.data["age"] == 77
    assert profile.health_enc == {"injuries": f"{MARK} knee"}
    # and A really did write to A's own rows
    mine = await db.get(Profile, user_a_with_data.id)
    assert mine is not None
    assert mine.data["age"] == 20


async def test_upload_job_belongs_to_the_uploader_only(
    client: httpx.AsyncClient,
    db: AsyncSession,
    auth: dict[str, str],
    user_b: User,
    user: User,
    upload_dir: object,
) -> None:
    r = await client.post(
        "/api/v1/uploads", headers=auth, files={"file": ("run.gpx", b"<gpx/>", "text/xml")}
    )
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    job = await db.get(Job, job_id)
    assert job is not None
    assert job.user_id == user.id
    # B cannot poll A's job; A can
    assert (
        await client.get(f"/api/v1/jobs/{job_id}", headers=auth_header(B_ID))
    ).status_code == 404
    assert (await client.get(f"/api/v1/jobs/{job_id}", headers=auth)).status_code == 200


async def test_identity_comes_only_from_signed_initdata(
    client: httpx.AsyncClient, user: User, user_b: User
) -> None:
    """No query/body/header parameter can select another user: the id is in signed initData."""
    r = await client.get(
        f"/api/v1/me?user_id={user_b.id}&telegram_id={B_ID}",
        headers={**auth_header(ALLOWED_ID), "X-User-Id": str(user_b.id)},
    )
    assert r.status_code == 200
    assert r.json()["user"]["telegram_id"] == ALLOWED_ID
    assert MARK not in r.text
