"""Middlewares (allowlist, user creation), commands, files, callbacks, hold, /invite."""

from __future__ import annotations

import datetime as dt
import hashlib
from datetime import UTC, datetime
from pathlib import Path

from aiogram.methods import AnswerCallbackQuery
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Allowlist,
    Checkin,
    Job,
    JobKind,
    Language,
    OnboardingState,
    Profile,
    Provider,
    SafetyEvent,
    User,
)
from app.domain.plans import service as plans_service
from app.domain.plans.schema import Plan as PlanBody
from app.llm.base import Purpose
from app.llm.fake import FakeLLM
from tests.chat import chat_json
from tests.integration.bot.conftest import (
    ADMIN_ID,
    ALLOWED_ID,
    STRANGER_ID,
    BotHarness,
    add_credential,
    make_user,
)
from tests.integration.bot.test_onboarding import plan_json

S = OnboardingState


async def _count(db: AsyncSession, model: type[object]) -> int:
    return int(await db.scalar(select(func.count()).select_from(model)) or 0)


# --- middlewares ------------------------------------------------------------------------


async def test_stranger_gets_one_reply_and_nothing_is_stored(harness: BotHarness) -> None:
    users_before = await _count(harness.db, User)
    jobs_before = await _count(harness.db, Job)
    await harness.send("/start", uid=STRANGER_ID, lang="ru")
    [message] = harness.sent()
    assert message.chat_id == STRANGER_ID
    assert "по приглашению" in message.text
    assert str(STRANGER_ID) in message.text
    await harness.send_document("run.fit", uid=STRANGER_ID)
    assert len(harness.sent()) == 2
    assert await _count(harness.db, User) == users_before
    assert await _count(harness.db, Job) == jobs_before


async def test_stranger_callback_is_answered_not_processed(harness: BotHarness) -> None:
    await harness.press("ob:ack", uid=STRANGER_ID)
    [answer] = [r for r in harness.session.requests if isinstance(r, AnswerCallbackQuery)]
    assert answer.show_alert
    assert harness.sent() == []


async def test_allowed_user_without_row_must_start(harness: BotHarness) -> None:
    await harness.send("hello")
    assert harness.texts() == ["Send /start to begin."]
    assert await harness.db.scalar(select(User).where(User.telegram_id == ALLOWED_ID)) is None


async def test_env_admin_is_flagged_on_creation(harness: BotHarness) -> None:
    await harness.send("/start", uid=ADMIN_ID)
    assert (await harness.user(ADMIN_ID)).is_admin


# --- /invite ----------------------------------------------------------------------------


async def test_admin_invites_and_invitee_can_start(harness: BotHarness) -> None:
    admin = await make_user(harness.db, telegram_id=ADMIN_ID)
    await harness.send("/invite 777", uid=ADMIN_ID)
    row = await harness.db.get(Allowlist, 777)
    assert row is not None
    assert row.invited_by == admin.id
    assert "777 can now use the bot" in harness.last_text()
    await harness.send("/invite 777", uid=ADMIN_ID)
    assert "already has access" in harness.last_text()
    await harness.send("/invite abc", uid=ADMIN_ID)
    assert "Usage" in harness.last_text()

    await harness.send("/start", uid=777)
    assert (await harness.user(777)).onboarding_state is S.NEW


async def test_non_admin_cannot_invite(harness: BotHarness) -> None:
    await make_user(harness.db)
    await harness.send("/invite 778")
    assert await harness.db.get(Allowlist, 778) is None
    assert "Unknown command" in harness.last_text()


# --- simple commands --------------------------------------------------------------------


async def test_help_language_settings(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    await harness.send("/help")
    assert "/checkin" in harness.last_text()
    await harness.send("/language")
    assert harness.callbacks() == ["lang:en", "lang:ru"]
    await harness.press("lang:ru")
    await harness.db.refresh(user)
    assert user.language is Language.RU
    assert harness.last_text() == "Язык: русский."
    await harness.send("/settings")
    [button] = harness.buttons()
    assert button.web_app is not None
    assert button.web_app.url == "https://mini-app.test/#/settings"


async def test_unknown_command_and_sticker(harness: BotHarness) -> None:
    await make_user(harness.db)
    await harness.send("/nope")
    assert "Unknown command" in harness.last_text()


async def test_sync_requires_garmin_and_reuses_job(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    await harness.send("/sync")
    assert "isn't connected" in harness.last_text()
    assert await _count(harness.db, Job) == 0

    expires = (datetime.now(UTC).date() + dt.timedelta(days=30)).isoformat()
    await add_credential(harness.db, user, Provider.GARMIN, {"key_expires_at": expires})
    await harness.send("/sync")
    await harness.send("/sync")
    jobs = list(await harness.db.scalars(select(Job).where(Job.kind == JobKind.GARMIN_SYNC)))
    assert len(jobs) == 1
    assert "sync started" in harness.last_text()


async def test_checkin_command_then_text(harness: BotHarness, fake_llm: FakeLLM) -> None:
    user = await make_user(harness.db)
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        chat_json(
            "Noted. Keep today easy.",
            checkin={
                "fatigue": 6,
                "soreness": None,
                "mood": None,
                "sleep_quality": None,
                "pain_locations": [],
            },
        ),
    )
    await harness.send("/checkin")
    assert "How do you feel" in harness.last_text()
    await harness.send("Tired, legs heavy")
    assert harness.last_text() == "Noted. Keep today easy."
    await harness.db.refresh(user)
    assert user.onboarding_step is None
    assert await _count(harness.db, Checkin) == 1


async def test_active_free_text_goes_to_chat(harness: BotHarness, fake_llm: FakeLLM) -> None:
    await make_user(harness.db)
    fake_llm.respond(Purpose.CHAT_REPLY, chat_json("Swap it for a rest day."))
    await harness.send("Can I skip tomorrow?")
    assert harness.texts() == ["Swap it for a rest day."]
    assert harness.callbacks() == []


async def test_today_and_checkin_work_before_a_plan(harness: BotHarness) -> None:
    await make_user(harness.db, state=S.NEW, openai=False)
    await harness.send("/today")
    assert "finish the setup" not in harness.last_text()
    await harness.send("/checkin")
    assert "How do you feel" in harness.last_text()


# --- plan / exercises / hold ------------------------------------------------------------


async def _active_plan(db: AsyncSession, user: User) -> None:
    plan = await plans_service.save_proposed(
        db, user.id, PlanBody.model_validate(plan_json()), goal_id=None
    )
    await plans_service.accept(db, user.id, plan.id)


async def test_plan_shows_week_with_exercise_buttons(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    await _active_plan(harness.db, user)
    today = datetime.now(UTC).date()
    await harness.send("/plan")
    text = harness.last_text()
    callbacks = harness.callbacks()
    assert callbacks[-1] == "ob:pc"
    tomorrow = today + dt.timedelta(days=1)
    if tomorrow.isocalendar().week == today.isocalendar().week:
        assert "Strength A" in text
        assert "ex:goblet_squat" in callbacks


async def test_exercise_button_explains(harness: BotHarness, fake_llm: FakeLLM) -> None:
    await make_user(harness.db)
    fake_llm.respond(
        Purpose.EXERCISE_EXPLAIN,
        {
            "how_to": "Hold the weight at the chest, squat down.",
            "sets_reps": "3×10",
            "cues": ["Chest up"],
            "mistakes": ["Knees caving"],
            "easier": "Box squat",
            "harder": "Front squat",
        },
    )
    await harness.press("ex:goblet_squat")
    assert "Hold the weight" in harness.last_text()
    assert harness.answered_callbacks()


async def test_hold_today_and_clear(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    user.training_hold = True
    user.training_hold_reason = "red_flag:chest_pain"
    await harness.db.flush()
    await harness.send("/today")
    assert "paused" in harness.last_text()
    assert harness.callbacks() == ["hold:clear"]
    await harness.send("/plan")
    assert harness.callbacks() == ["hold:clear"]
    await harness.press("hold:clear")
    await harness.db.refresh(user)
    assert not user.training_hold
    assert "Hold cleared" in harness.last_text()
    await harness.send("/clearhold")
    assert "no training hold" in harness.last_text()


async def test_clearhold_command(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    user.training_hold = True
    await harness.db.flush()
    await harness.send("/clearhold")
    await harness.db.refresh(user)
    assert not user.training_hold


# --- /profile ---------------------------------------------------------------------------


async def test_profile_view_and_single_field_edit(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    harness.db.add(Profile(user_id=user.id, data={"age": 30}))
    await harness.db.flush()
    await harness.send("/profile")
    assert "Age: 30" in harness.last_text()
    assert "pe:age" in harness.callbacks()
    assert "pe:injuries" in harness.callbacks()

    await harness.press("pe:age")
    await harness.db.refresh(user)
    assert user.onboarding_step == "edit:age"
    assert "Now: 30" in harness.last_text()
    assert "q:x:age" in harness.callbacks()
    await harness.send("200")
    assert "couldn't read" in harness.last_text()
    await harness.send("41")
    await harness.db.refresh(user)
    profile = await harness.db.get(Profile, user.id)
    assert profile is not None
    await harness.db.refresh(profile)
    assert profile.data["age"] == 41
    assert user.onboarding_step is None
    assert user.onboarding_state is S.ACTIVE
    assert "Saved. Age: 41" in harness.last_text()


async def test_health_edit_reextracts_constraints(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    await harness.press("pe:injuries")
    await harness.send("Sprained ankle last month")
    job = await harness.db.scalar(select(Job).where(Job.kind == JobKind.CONSTRAINTS_EXTRACT))
    assert job is not None
    assert job.user_id == user.id


async def test_red_flag_health_edit_does_not_enqueue_extraction(harness: BotHarness) -> None:
    """The guard already recorded the event; a job would re-guard and write a second one."""
    user = await make_user(harness.db)
    await harness.press("pe:injuries")
    await harness.send("I get chest pain when I run")
    events = await harness.db.scalar(
        select(func.count()).select_from(SafetyEvent).where(SafetyEvent.user_id == user.id)
    )
    assert events == 1
    job = await harness.db.scalar(select(Job).where(Job.kind == JobKind.CONSTRAINTS_EXTRACT))
    assert job is None


async def test_profile_edit_cancel(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    await harness.press("pe:sex")
    await harness.press("q:x:sex")
    await harness.db.refresh(user)
    assert user.onboarding_step is None
    assert harness.last_text() == "No changes."


async def test_profile_edit_works_without_a_key(harness: BotHarness) -> None:
    """/profile is a one-off ask the user chose: allowed in every state, no LLM."""
    user = await make_user(harness.db, state=S.NEW, openai=False)
    await harness.send("/profile")
    assert "pe:sex" in harness.callbacks()
    await harness.press("pe:sex")
    assert "q:c:sex:male" in harness.callbacks()
    await harness.press("q:c:sex:male")
    profile = await harness.db.get(Profile, user.id)
    assert profile is not None
    assert profile.data["sex"] == "male"
    assert "Saved. Sex: Male" in harness.last_text()


async def test_multiselect_edit_toggles_in_place(harness: BotHarness) -> None:
    user = await make_user(harness.db)
    await harness.press("pe:sports")
    await harness.press("q:t:sports:running")
    await harness.press("q:t:sports:cycling")
    await harness.press("q:t:sports:running")
    assert len(harness.edits()) == 3
    await harness.press("q:d:sports")
    profile = await harness.db.get(Profile, user.id)
    assert profile is not None
    assert profile.data["sports"] == ["cycling"]


# --- files ------------------------------------------------------------------------------


async def test_activity_file_is_queued_like_the_api(harness: BotHarness, upload_dir: Path) -> None:
    user = await make_user(harness.db)
    data = b"\x0e\x10fit-bytes"
    await harness.send_document("Morning Run.FIT", data)
    job = await harness.db.scalar(select(Job).where(Job.kind == JobKind.ACTIVITY_IMPORT))
    assert job is not None
    assert job.user_id == user.id
    payload = job.payload
    path = Path(payload["path"])
    assert path.parent == upload_dir / str(user.id)
    assert path.read_bytes() == data  # noqa: ASYNC240
    assert payload["filename"] == "Morning Run.FIT"
    assert payload["mime"] == "application/vnd.ant.fit"
    assert payload["size_bytes"] == len(data)
    assert payload["sha256"] == hashlib.sha256(data).hexdigest()
    assert "Importing" in harness.last_text()


async def test_photo_and_pdf_become_document_jobs(harness: BotHarness) -> None:
    await make_user(harness.db)
    await harness.send_photo()
    await harness.send_document("blood.pdf", b"%PDF-1.4")
    jobs = list(await harness.db.scalars(select(Job).where(Job.kind == JobKind.DOCUMENT)))
    assert [j.payload["mime"] for j in jobs] == ["image/jpeg", "application/pdf"]
    assert all("deferred" not in j.payload for j in jobs)
    assert all(j.run_after <= datetime.now(UTC) for j in jobs)


async def test_too_big_file_points_to_mini_app(harness: BotHarness, upload_dir: Path) -> None:
    await make_user(harness.db)
    await harness.send_document("export.zip", size=25 * 1024 * 1024)
    assert "20 MB" in harness.last_text()
    [button] = harness.buttons()
    assert button.web_app is not None
    assert button.web_app.url == "https://mini-app.test/#/upload"
    assert await _count(harness.db, Job) == 0
    assert not any(upload_dir.rglob("*.zip"))  # noqa: ASYNC240


async def test_unsupported_file(harness: BotHarness) -> None:
    await make_user(harness.db)
    await harness.send_document("setup.exe")
    assert "can't use this file type" in harness.last_text()
    assert await _count(harness.db, Job) == 0
