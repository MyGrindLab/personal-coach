"""Onboarding state machine through the real dispatcher: every transition, skip, re-ask on
invalid input, red-flag health answers, CONNECT advance (bot button + worker job),
GOAL_CONFIRM branches, plan change + accept → ACTIVE, and resume after a restart."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.app import build_dispatcher
from app.db.models import (
    Goal,
    GoalStatus,
    Job,
    JobKind,
    Language,
    OnboardingState,
    PlanStatus,
    Profile,
    Provider,
    SafetyEvent,
    User,
)
from app.db.models import Plan as PlanRow
from app.domain import goals as goals_domain
from app.domain.goals import GoalAssessment
from app.jobs.handlers import JobContext
from app.jobs.onboarding_jobs import handle_onboarding_advance
from app.llm.base import Purpose
from app.llm.fake import FakeLLM
from app.notify.fake import FakeNotifier
from tests.integration.bot.conftest import (
    ALLOWED_ID,
    BotHarness,
    add_credential,
    make_user,
)

S = OnboardingState


def _tomorrow() -> dt.date:
    return datetime.now(UTC).date() + dt.timedelta(days=1)


def plan_json(title: str = "Base block") -> dict[str, Any]:
    day = _tomorrow()
    return {
        "title": title,
        "rationale": "Build aerobic base",
        "phases": [{"name": "Base", "weeks": 4, "focus": "aerobic"}],
        "weeks": [
            {
                "index": 1,
                "start_date": day.isoformat(),
                "focus": "easy",
                "sessions": [
                    {
                        "date": day.isoformat(),
                        "sport": "strength",
                        "type": "strength",
                        "title": "Strength A",
                        "duration_min": 40,
                        "intensity": {"hr_zone": None, "pace_min_km": None, "rpe": 6},
                        "blocks": [
                            {
                                "kind": "main",
                                "description": "circuit",
                                "repeats": None,
                                "exercises": [
                                    {
                                        "exercise_key": "goblet_squat",
                                        "name": "Goblet squat",
                                        "sets": 3,
                                        "reps": 10,
                                        "duration_s": None,
                                        "rest_s": 60,
                                        "load_hint": None,
                                        "tags": [],
                                    }
                                ],
                            }
                        ],
                        "why": "base strength",
                    }
                ],
            }
        ],
    }


ASSESSMENT = {
    "sport": "running",
    "target": {"distance_km": 42.2, "target_time_s": 10800, "event_date": None, "metric": None},
    "realistic": False,
    "reason": "Too fast for the current volume.",
    "adjusted_target": {
        "distance_km": 21.1,
        "target_time_s": 6600,
        "event_date": None,
        "metric": None,
    },
    "adjusted_description": "Half marathon in 1:50",
}


# --- start / disclaimer ---------------------------------------------------------------


async def test_start_creates_user_with_telegram_language_and_shows_disclaimer(
    harness: BotHarness,
) -> None:
    await harness.send("/start", lang="ru-RU")
    user = await harness.user()
    assert user.language is Language.RU
    assert user.onboarding_state is S.DISCLAIMER
    [message] = harness.sent()
    assert "не врач" in message.text
    assert harness.callbacks(message) == ["ob:ack"]


async def test_disclaimer_ack_starts_the_interview(harness: BotHarness) -> None:
    await harness.send("/start")
    await harness.press("ob:ack")
    user = await harness.user()
    assert (user.onboarding_state, user.onboarding_step) == (S.PROFILE, "age")
    assert "How old are you?" in harness.last_text()
    assert "q:s:age" in harness.callbacks()


async def test_text_before_ack_repeats_the_disclaimer(harness: BotHarness) -> None:
    await harness.send("/start")
    harness.clear()
    await harness.send("hello")
    assert (await harness.user()).onboarding_state is S.DISCLAIMER
    assert harness.callbacks() == ["ob:ack"]


# --- the interview ----------------------------------------------------------------------


async def test_full_interview_with_invalid_input_skips_and_multiselect(
    harness: BotHarness,
) -> None:
    await harness.send("/start")
    await harness.press("ob:ack")

    await harness.send("not a number")
    assert "couldn't read" in harness.last_text()
    assert (await harness.user()).onboarding_step == "age"
    await harness.send("34")
    await harness.press("q:c:sex:female")
    await harness.send("1.80")  # metres → cm
    await harness.press("q:s:weight_kg")
    assert "Skipped." in harness.texts()[-2]

    # multi-select: toggles edit the keyboard in place, Done advances
    await harness.press("q:t:sports:running")
    await harness.press("q:t:sports:cycling")
    await harness.press("q:t:sports:running")
    assert len(harness.edits()) == 3
    await harness.press("q:d:sports")
    await harness.press("q:c:experience:intermediate")
    await harness.send("5 h, 30 km")
    await harness.send("mon, wed, sat")
    await harness.send("1 h")
    await harness.press("q:d:equipment")  # nothing selected → skipped
    await harness.send("gym")
    user = await harness.user()
    assert (user.onboarding_state, user.onboarding_step) == (S.HEALTH, "injuries")

    await harness.send("Old knee injury, 2023, fine now")
    await harness.press("q:c:health_issues:none")
    await harness.press("q:s:medications")
    await harness.send("Prefer mornings")
    user = await harness.user()
    assert (user.onboarding_state, user.onboarding_step) == (S.DOCS, None)
    assert "ob:docs" in harness.callbacks()

    profile = await harness.db.get(Profile, user.id)
    assert profile is not None
    data = profile.data
    assert data["age"] == 34
    assert data["sex"] == "female"
    assert data["height_cm"] == 180.0
    assert data["sports"] == ["cycling"]
    assert data["experience"] == "intermediate"
    assert data["weekly_volume"] == {"hours": 5.0, "km": 30.0}
    assert data["availability"] == {"days": ["mon", "wed", "sat"], "minutes": 60}
    assert data["location"] == "gym"
    assert set(data["skipped"]) == {"weight_kg", "equipment", "medications"}
    assert profile.health_enc == {
        "injuries": "Old knee injury, 2023, fine now",
        "health_issues": "none",
        "medications": None,
        "preferences": "Prefer mornings",
    }
    assert not user.training_hold


async def test_red_flag_health_answer_sets_hold_and_continues(harness: BotHarness) -> None:
    user = await make_user(harness.db, state=S.HEALTH, step="health_issues", openai=False)
    await harness.send("I fainted twice during runs")
    await harness.db.refresh(user)
    assert user.training_hold
    assert user.onboarding_step == "medications"
    texts = harness.texts()
    assert "Stop training" in texts[0]
    assert harness.callbacks(harness.sent()[0]) == ["hold:clear"]
    assert "medications" in texts[1].lower()
    event = await harness.db.scalar(select(SafetyEvent).where(SafetyEvent.user_id == user.id))
    assert event is not None
    assert event.matched == ["fainting"]


async def test_callback_for_another_question_is_outdated(harness: BotHarness) -> None:
    user = await make_user(harness.db, state=S.PROFILE, step="height_cm", openai=False)
    await harness.press("q:c:sex:male")
    await harness.db.refresh(user)
    assert user.onboarding_step == "height_cm"
    assert "no longer active" in harness.last_text()


async def test_state_survives_restart(harness: BotHarness, db: AsyncSession) -> None:
    await make_user(db, state=S.PROFILE, step="weight_kg", openai=False)

    @asynccontextmanager
    async def factory() -> AsyncIterator[AsyncSession]:
        yield db

    # A new dispatcher = a restarted bot process; the state comes from the DB.
    harness.dp = build_dispatcher(factory)
    await harness.send("/start")
    assert "weight in kg" in harness.last_text()


# --- docs → connect → goal --------------------------------------------------------------


async def test_docs_done_enters_connect_with_mini_app_button(harness: BotHarness) -> None:
    await make_user(harness.db, state=S.DOCS, openai=False)
    await harness.press("ob:docs")
    user = await harness.user()
    assert user.onboarding_state is S.CONNECT
    buttons = harness.buttons()
    assert buttons[0].web_app is not None
    assert buttons[0].web_app.url == "https://mini-app.test/#/connect"
    assert harness.callbacks() == ["ob:cc"]


async def test_connect_check_without_key_stays(harness: BotHarness) -> None:
    await make_user(harness.db, state=S.CONNECT, openai=False)
    await harness.press("ob:cc")
    assert (await harness.user()).onboarding_state is S.CONNECT
    assert "don't see a valid OpenAI key" in harness.last_text()


async def test_connect_check_with_key_advances_and_releases_deferred_docs(
    harness: BotHarness, upload_dir: Any
) -> None:
    user = await make_user(harness.db, state=S.DOCS, openai=False)
    harness.db.add(Profile(user_id=user.id, data={}, health_enc={"injuries": "knee"}))
    await harness.db.flush()
    await harness.send_document("report.pdf", b"%PDF-1.4 test")
    job = await harness.db.scalar(select(Job).where(Job.kind == JobKind.DOCUMENT))
    assert job is not None
    assert job.payload["deferred"] is True
    assert job.run_after > datetime.now(UTC) + dt.timedelta(days=29)
    assert "once your OpenAI key is connected" in harness.last_text()

    await harness.press("ob:docs")
    await add_credential(harness.db, user, Provider.OPENAI)
    await harness.press("ob:cc")
    await harness.db.refresh(user)
    await harness.db.refresh(job)
    assert user.onboarding_state is S.GOAL
    assert job.run_after <= datetime.now(UTC)
    kinds = set(await harness.db.scalars(select(Job.kind).where(Job.user_id == user.id)))
    assert JobKind.CONSTRAINTS_EXTRACT in kinds
    assert "OpenAI key connected." in harness.texts()[-2]
    assert "What's your goal?" in harness.last_text()


async def test_onboarding_advance_job_moves_connect_to_goal(db: AsyncSession) -> None:
    user = await make_user(db, state=S.CONNECT)
    notifier = FakeNotifier()
    job = Job(kind=JobKind.ONBOARDING_ADVANCE, user_id=user.id, payload={})
    db.add(job)
    await db.flush()
    await handle_onboarding_advance(JobContext(notifier=notifier), db, job)
    assert user.onboarding_state is S.GOAL
    texts = [m.text for m in notifier.to(ALLOWED_ID)]
    assert texts[0] == "OpenAI key connected."
    assert "What's your goal?" in texts[1]
    # No health answers → no constraint extraction job.
    assert await db.scalar(select(Job).where(Job.kind == JobKind.CONSTRAINTS_EXTRACT)) is None

    # Second delivery (or the bot button won the race): no-op, no message.
    await handle_onboarding_advance(JobContext(notifier=notifier), db, job)
    assert len(notifier.sent) == 2


async def test_onboarding_advance_job_without_key_is_noop(db: AsyncSession) -> None:
    user = await make_user(db, state=S.CONNECT, openai=False)
    notifier = FakeNotifier()
    job = Job(kind=JobKind.ONBOARDING_ADVANCE, user_id=user.id, payload={})
    db.add(job)
    await db.flush()
    await handle_onboarding_advance(JobContext(notifier=notifier), db, job)
    assert user.onboarding_state is S.CONNECT
    assert notifier.sent == []


# --- goal / plan ------------------------------------------------------------------------


async def test_goal_accept_adjusted_then_plan_change_then_accept(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.GOAL)
    fake_llm.respond(Purpose.GOAL_ASSESSMENT, ASSESSMENT)
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json("First"), plan_json("Second"))

    await harness.send("Marathon in 3 hours")
    await harness.db.refresh(user)
    assert user.onboarding_state is S.GOAL_CONFIRM
    goal = await harness.db.scalar(select(Goal).where(Goal.user_id == user.id))
    assert goal is not None
    assert harness.callbacks() == [f"ob:ga:{goal.id}", f"ob:gk:{goal.id}", "ob:gr"]
    assert "Half marathon in 1:50" in harness.last_text()

    await harness.press(f"ob:ga:{goal.id}")
    await harness.db.refresh(user)
    await harness.db.refresh(goal)
    assert goal.status is GoalStatus.ACTIVE
    assert goal.target["distance_km"] == 21.1
    assert user.onboarding_state is S.PLAN_PROPOSED
    first = await harness.db.scalar(select(PlanRow).where(PlanRow.user_id == user.id))
    assert first is not None
    callbacks = harness.callbacks()
    assert callbacks[:2] == [f"ob:pa:{first.id}", "ob:pc"]
    assert "ex:goblet_squat" in callbacks
    assert "First" in harness.last_text()

    await harness.press("ob:pc")
    assert "What should I change?" in harness.last_text()
    await harness.send("No runs on Monday")
    assert len(fake_llm.calls_for(Purpose.PLAN_GENERATE)) == 2
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE)[-1].messages[-1].content == (
        "No runs on Monday"
    )
    await harness.db.refresh(first)
    assert first.status is PlanStatus.SUPERSEDED
    second = await harness.db.scalar(
        select(PlanRow).where(PlanRow.user_id == user.id, PlanRow.status == PlanStatus.PROPOSED)
    )
    assert second is not None
    assert "Second" in harness.last_text()

    # The superseded proposal can't be accepted.
    await harness.press(f"ob:pa:{first.id}")
    assert "no longer pending" in harness.last_text()
    await harness.press(f"ob:pa:{second.id}")
    await harness.db.refresh(user)
    await harness.db.refresh(second)
    assert user.onboarding_state is S.ACTIVE
    assert second.status is PlanStatus.ACTIVE
    assert "Plan accepted" in harness.last_text()


async def test_goal_keep_mine_and_rephrase(harness: BotHarness, fake_llm: FakeLLM) -> None:
    user = await make_user(harness.db, state=S.GOAL_CONFIRM)
    goal = await goals_domain.create_proposed(
        harness.db, user.id, "Marathon in 3 hours", GoalAssessment.model_validate(ASSESSMENT)
    )
    await harness.press("ob:gr")
    await harness.db.refresh(user)
    assert user.onboarding_state is S.GOAL
    assert "again" in harness.last_text()

    user.onboarding_state = S.GOAL_CONFIRM
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json())
    await harness.press(f"ob:gk:{goal.id}")
    await harness.db.refresh(goal)
    assert goal.status is GoalStatus.ACTIVE
    assert goal.target["distance_km"] == 42.2
    assert (await harness.user()).onboarding_state is S.PLAN_PROPOSED


async def test_goal_red_flag_stays_in_goal_without_llm(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    await make_user(harness.db, state=S.GOAL)
    await harness.send("I want a marathon but I have chest pain on runs")
    user = await harness.user()
    assert user.onboarding_state is S.GOAL
    assert user.training_hold
    assert fake_llm.calls == []
    assert harness.callbacks() == ["hold:clear"]


async def test_goal_command_from_active_and_cancel(harness: BotHarness, fake_llm: FakeLLM) -> None:
    user = await make_user(harness.db, state=S.ACTIVE)
    from app.domain.plans import service as plans_service
    from app.domain.plans.schema import Plan as PlanBody

    plan = await plans_service.save_proposed(
        harness.db, user.id, PlanBody.model_validate(plan_json()), goal_id=None
    )
    await plans_service.accept(harness.db, user.id, plan.id)
    await harness.send("/goal")
    await harness.db.refresh(user)
    assert user.onboarding_state is S.GOAL
    assert harness.callbacks() == ["ob:px"]
    await harness.press("ob:px")
    await harness.db.refresh(user)
    assert user.onboarding_state is S.ACTIVE
    assert "current plan stays" in harness.last_text()


async def test_goal_command_during_setup_resumes(harness: BotHarness) -> None:
    await make_user(harness.db, state=S.PROFILE, step="age", openai=False)
    await harness.send("/goal")
    assert (await harness.user()).onboarding_state is S.PROFILE
    assert "finish the setup" in harness.texts()[0]
    assert "How old" in harness.last_text()


async def test_plan_generation_failure_offers_retry(harness: BotHarness, fake_llm: FakeLLM) -> None:
    from app.llm.base import LLMUnavailable

    user = await make_user(harness.db, state=S.PLAN_PROPOSED)
    fake_llm.respond(Purpose.PLAN_GENERATE, LLMUnavailable("down"), plan_json())
    await harness.press("ob:pr")
    assert "ob:pr" in harness.callbacks()
    await harness.press("ob:pr")
    assert harness.callbacks()[0].startswith("ob:pa:")
    await harness.db.refresh(user)
    assert user.onboarding_state is S.PLAN_PROPOSED


async def test_user_row_is_reused_on_second_start(harness: BotHarness, db: AsyncSession) -> None:
    await harness.send("/start")
    await harness.send("/start")
    count = len(list(await db.scalars(select(User).where(User.telegram_id == ALLOWED_ID))))
    assert count == 1
