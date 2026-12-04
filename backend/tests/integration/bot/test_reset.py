"""`domain.reset`: start over vs delete everything, table by table, plus the bot's `/reset`
confirmation (expiry, stale messages) and `POST /api/v1/me/reset`.

`seed()` puts one row in every table with a `user_id` column; the classification test fails
when a new user-owned table isn't listed in `domain.reset` (and seeded here).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.main import create_app
from app.db.base import Base
from app.db.models import (
    Activity,
    ActivitySource,
    Allowlist,
    Checkin,
    ConstraintKind,
    ConstraintSource,
    Credential,
    CredentialStatus,
    DailyMetric,
    Document,
    ExerciseExplanation,
    Goal,
    HealthConstraint,
    Job,
    JobKind,
    JobStatus,
    Message,
    MessageKind,
    MessageRole,
    OnboardingState,
    Physiology,
    Plan,
    PlanSession,
    Profile,
    Provider,
    SafetyEvent,
    SafetySource,
    SentNotification,
    SyncState,
    User,
)
from app.domain import reset
from app.llm.base import Purpose
from app.llm.fake import FakeLLM
from tests.chat import chat_json
from tests.initdata_signer import auth_header
from tests.integration.bot.conftest import ALLOWED_ID, OTHER_ALLOWED_ID, BotHarness

S = OnboardingState
USER_TABLES = frozenset(t.name for t in Base.metadata.sorted_tables if "user_id" in t.c)


async def seed(db: AsyncSession, telegram_id: int, upload_dir: Path) -> tuple[User, Path]:
    """A user with one row in every user-owned table (+ a garmin_sync job and an upload)."""
    user = User(
        telegram_id=telegram_id,
        timezone="Europe/Berlin",
        onboarding_state=S.ACTIVE,
        training_hold=True,
        training_hold_reason="red_flag:chest_pain",
    )
    db.add(user)
    await db.flush()
    uid = user.id
    today = datetime.now(UTC).date()
    upload = upload_dir / str(uid) / "doc.pdf"
    upload.parent.mkdir(parents=True)
    upload.write_bytes(b"%PDF")
    goal = Goal(user_id=uid, description="10k", target={})
    db.add(goal)
    await db.flush()
    plan = Plan(user_id=uid, goal_id=goal.id, body={})
    activity = Activity(
        user_id=uid, source=ActivitySource.UPLOAD, start_time=datetime.now(UTC), sport="running"
    )
    document = Document(user_id=uid, filename="doc.pdf", mime="application/pdf")
    db.add_all([plan, activity, document])
    await db.flush()
    db.add_all(
        [
            Profile(user_id=uid, data={"age": 30}, health_enc={"injuries": "knee"}, meta={"a": 1}),
            HealthConstraint(
                user_id=uid,
                kind=ConstraintKind.MAX_HR_ZONE,
                value={"zone": 2},
                source=ConstraintSource.DOCUMENT,
                document_id=document.id,
            ),
            Credential(
                user_id=uid,
                provider=Provider.OPENAI,
                secret_enc="sk-test",
                last4="test",
                status=CredentialStatus.VALID,
            ),
            Credential(user_id=uid, provider=Provider.GARMIN, secret_enc="g", last4="gggg"),
            SyncState(user_id=uid),
            PlanSession(
                plan_id=plan.id, user_id=uid, date=today, payload={}, activity_id=activity.id
            ),
            Checkin(user_id=uid, local_date=today, text_enc="tired"),
            Message(user_id=uid, role=MessageRole.USER, kind=MessageKind.CHAT, content_enc="hello"),
            SafetyEvent(user_id=uid, source=SafetySource.CHAT, matched=["chest_pain"]),
            DailyMetric(user_id=uid, date=today),
            Physiology(user_id=uid),
            Job(
                user_id=uid,
                kind=JobKind.DOCUMENT,
                payload={"path": str(upload), "deferred": True},
            ),
            Job(user_id=uid, kind=JobKind.GARMIN_SYNC, payload={}),
            SentNotification(user_id=uid, kind="morning", key=today.isoformat()),
        ]
    )
    await db.flush()
    return user, upload


async def counts(db: AsyncSession, user_id: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for table in Base.metadata.sorted_tables:
        if "user_id" in table.c:
            column = table.c.user_id
        elif table.name == "users":
            column = table.c.id
        else:
            continue
        out[table.name] = int(
            await db.scalar(select(func.count()).select_from(table).where(column == user_id)) or 0
        )
    return out


def test_every_user_owned_table_is_classified() -> None:
    assert reset.START_OVER_DELETES.isdisjoint(reset.START_OVER_KEEPS)
    assert reset.START_OVER_DELETES | (reset.START_OVER_KEEPS - {"users"}) == USER_TABLES


async def test_seed_covers_every_user_owned_table(db: AsyncSession, upload_dir: Path) -> None:
    user, _ = await seed(db, 6001, upload_dir)
    found = await counts(db, user.id)
    assert {name for name, n in found.items() if n} == USER_TABLES | {"users"}


async def test_start_over_deletes_coaching_data_and_keeps_account_and_garmin(
    db: AsyncSession, upload_dir: Path
) -> None:
    user, upload = await seed(db, 6001, upload_dir)
    other, other_upload = await seed(db, 6002, upload_dir)
    db.add(ExerciseExplanation(exercise_key="squat", language="en", content={"how_to": "x"}))
    await db.flush()
    before_other = await counts(db, other.id)

    result = await reset.start_over(db, user)
    assert upload.exists()  # files go only after the commit
    reset.remove_files(result)

    after = await counts(db, user.id)
    for table in reset.START_OVER_DELETES - {"jobs"}:
        assert after[table] == 0, table
    for table in reset.START_OVER_KEEPS:
        assert after[table] >= 1, table
    assert after["credentials"] == 2
    kinds = list(await db.scalars(select(Job.kind).where(Job.user_id == user.id)))
    assert kinds == [JobKind.GARMIN_SYNC]
    assert not upload.exists()
    assert (user.onboarding_state, user.training_hold, user.training_hold_reason) == (
        S.CHATTING,
        False,
        None,
    )
    assert user.timezone == "Europe/Berlin"
    assert await counts(db, other.id) == before_other
    assert other_upload.exists()
    assert await db.get(ExerciseExplanation, ("squat", "en")) is not None


async def test_start_over_without_a_valid_key_is_new(db: AsyncSession, upload_dir: Path) -> None:
    user, _ = await seed(db, 6001, upload_dir)
    credential = await db.get(Credential, (user.id, Provider.OPENAI))
    assert credential is not None
    credential.status = CredentialStatus.INVALID
    await reset.start_over(db, user)
    assert user.onboarding_state is S.NEW


async def test_start_over_keeps_a_running_job(db: AsyncSession, upload_dir: Path) -> None:
    user, _ = await seed(db, 6001, upload_dir)
    running = Job(user_id=user.id, kind=JobKind.MORNING, status=JobStatus.RUNNING, payload={})
    db.add(running)
    await db.flush()
    await reset.start_over(db, user)
    assert await db.get(Job, running.id) is not None


async def test_delete_user_data_removes_everything_but_the_allowlist(
    db: AsyncSession, upload_dir: Path
) -> None:
    user, upload = await seed(db, 6001, upload_dir)
    other, other_upload = await seed(db, 6002, upload_dir)
    db.add(Allowlist(telegram_id=6001, invited_by=other.id))
    db.add(Allowlist(telegram_id=6003, invited_by=user.id))
    await db.flush()
    before_other = await counts(db, other.id)
    uid = user.id

    result = await reset.delete_user_data(db, user)
    reset.remove_files(result)

    assert all(n == 0 for n in (await counts(db, uid)).values())
    assert not upload.parent.exists()
    assert await db.get(Allowlist, 6001) is not None
    invited = await db.get(Allowlist, 6003)
    assert invited is not None
    await db.refresh(invited)
    assert invited.invited_by is None
    assert await counts(db, other.id) == before_other
    assert other_upload.exists()


def test_remove_files_never_leaves_the_upload_dir(tmp_path: Path, upload_dir: Path) -> None:
    outside = tmp_path / "keep.txt"
    outside.write_text("x")
    reset.remove_files(reset.ResetResult(files=[outside], directories=[upload_dir, tmp_path]))
    assert outside.exists()
    assert upload_dir.exists()


# --- bot ------------------------------------------------------------------------------------


async def _bot_user(harness: BotHarness, upload_dir: Path) -> User:
    user, _ = await seed(harness.db, ALLOWED_ID, upload_dir)
    return user


async def test_reset_command_shows_three_choices(harness: BotHarness, upload_dir: Path) -> None:
    user = await _bot_user(harness, upload_dir)
    await harness.send("/reset")
    callbacks = harness.callbacks()
    assert len(callbacks) == 3
    stamp = (user.onboarding_step or "").removeprefix("reset:")
    assert callbacks == [f"rs:s:{stamp}", f"rs:d:{stamp}", "rs:x"]
    assert "Start over" in harness.last_text()


async def test_start_over_via_bot_then_chat_right_away(
    harness: BotHarness, upload_dir: Path, fake_llm: FakeLLM
) -> None:
    user = await _bot_user(harness, upload_dir)
    await harness.send("/reset")
    await harness.press(harness.callbacks()[0])
    await harness.db.refresh(user)
    assert user.onboarding_state is S.CHATTING
    assert not user.training_hold
    assert await harness.db.get(Profile, user.id) is None
    assert len(harness.last_text().splitlines()) <= 3
    assert "Just write to me" in harness.last_text()

    fake_llm.respond(Purpose.CHAT_REPLY, chat_json("Hi again."))
    await harness.send("hi")
    assert harness.last_text() == "Hi again."
    [call] = fake_llm.calls_for(Purpose.CHAT_REPLY)
    assert [m.content for m in call.messages[1:]] == ["hi"]  # no old history


async def test_delete_all_via_bot_then_start_again(harness: BotHarness, upload_dir: Path) -> None:
    user = await _bot_user(harness, upload_dir)
    harness.db.add(Allowlist(telegram_id=ALLOWED_ID))
    await harness.db.flush()
    uid = user.id
    await harness.send("/reset")
    await harness.press(harness.callbacks()[1])
    assert harness.last_text() == "All your data is deleted. Send /start to begin again."
    assert all(n == 0 for n in (await counts(harness.db, uid)).values())
    assert await harness.db.get(Allowlist, ALLOWED_ID) is not None
    await harness.send("/start")
    again = await harness.user()
    assert again.id != uid
    assert again.onboarding_state is S.NEW


async def test_cancel_keeps_everything(harness: BotHarness, upload_dir: Path) -> None:
    user = await _bot_user(harness, upload_dir)
    await harness.send("/reset")
    await harness.press("rs:x")
    assert harness.last_text() == "Cancelled."
    assert (await counts(harness.db, user.id))["profiles"] == 1
    assert user.onboarding_step is None


async def test_expired_or_stale_confirm_is_rejected(harness: BotHarness, upload_dir: Path) -> None:
    user = await _bot_user(harness, upload_dir)
    old = int((datetime.now(UTC) - dt.timedelta(minutes=11)).timestamp())
    user.onboarding_step = f"reset:{old}"
    await harness.db.flush()
    await harness.press(f"rs:d:{old}")
    assert "expired" in harness.last_text()
    assert (await counts(harness.db, user.id))["users"] == 1

    # A confirm from an earlier /reset message: a newer one replaced it.
    t0 = datetime.now(UTC)
    first = reset.prompt(user, now=t0 - dt.timedelta(seconds=30))
    reset.prompt(user, now=t0)
    assert first.buttons is not None
    stale = first.buttons[0][0].callback_data
    assert stale is not None
    outcome = await reset.on_callback(harness.db, user, stale, now=t0)
    assert outcome.result is None
    assert "expired" in outcome.replies[0].text
    assert (await counts(harness.db, user.id))["profiles"] == 1

    # A confirm after other activity (the step was replaced) is stale too.
    reset.prompt(user, now=t0)
    user.onboarding_step = None
    outcome = await reset.on_callback(harness.db, user, f"rs:s:{int(t0.timestamp())}", now=t0)
    assert outcome.result is None


async def test_confirm_within_ttl_works(db: AsyncSession, upload_dir: Path) -> None:
    user, _ = await seed(db, 6001, upload_dir)
    t0 = datetime.now(UTC)
    reply = reset.prompt(user, now=t0)
    assert reply.buttons is not None
    data = reply.buttons[0][0].callback_data
    assert data is not None
    outcome = await reset.on_callback(db, user, data, now=t0 + dt.timedelta(minutes=9))
    assert outcome.result is not None
    assert user.onboarding_state is S.CHATTING


# --- API ------------------------------------------------------------------------------------


@pytest.fixture
async def client(db: AsyncSession, upload_dir: Path) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_session] = _session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as http:
        yield http


async def test_api_start_over_returns_me(
    client: httpx.AsyncClient, db: AsyncSession, upload_dir: Path
) -> None:
    user, upload = await seed(db, ALLOWED_ID, upload_dir)
    other, _ = await seed(db, OTHER_ALLOWED_ID, upload_dir)
    before_other = await counts(db, other.id)
    response = await client.post(
        "/api/v1/me/reset", headers=auth_header(ALLOWED_ID), json={"scope": "start_over"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["onboarding_state"] == "chatting"
    assert body["user"]["training_hold"] is False
    assert body["connections"]["openai"]["status"] == "valid"
    assert (await counts(db, user.id))["profiles"] == 0
    assert not upload.exists()
    assert await counts(db, other.id) == before_other


async def test_api_delete_all_returns_204(
    client: httpx.AsyncClient, db: AsyncSession, upload_dir: Path
) -> None:
    user, upload = await seed(db, ALLOWED_ID, upload_dir)
    uid = user.id
    response = await client.post(
        "/api/v1/me/reset", headers=auth_header(ALLOWED_ID), json={"scope": "delete_all"}
    )
    assert response.status_code == 204
    assert response.content == b""
    assert all(n == 0 for n in (await counts(db, uid)).values())
    assert not upload.parent.exists()


@pytest.mark.parametrize("body", [{"scope": "everything"}, {}, {"scope": "start_over", "x": 1}])
async def test_api_reset_rejects_a_bad_scope(
    client: httpx.AsyncClient, db: AsyncSession, upload_dir: Path, body: dict[str, object]
) -> None:
    user, _ = await seed(db, ALLOWED_ID, upload_dir)
    response = await client.post("/api/v1/me/reset", headers=auth_header(ALLOWED_ID), json=body)
    assert response.status_code == 422
    assert (await counts(db, user.id))["profiles"] == 1
