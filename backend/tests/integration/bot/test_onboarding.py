"""Chat-first onboarding through the real dispatcher: /start without questions, the
"connect your key" reply, `new` → `chatting` (bot + worker job), profile facts merged from
chat (health encrypted + guarded), no nagging, goal and plan inline, plan accept → active,
and resume after a restart."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.app import build_dispatcher
from app.coach import prompts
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
from app.domain.plans import service as plans_service
from app.domain.plans.schema import Plan as PlanBody
from app.jobs.handlers import JobContext
from app.jobs.onboarding_jobs import handle_onboarding_advance
from app.llm.base import LLMUnavailable, Purpose
from app.llm.fake import FakeLLM
from app.notify.fake import FakeNotifier
from tests.chat import chat_json, updates
from tests.integration.bot.conftest import (
    ALLOWED_ID,
    BotHarness,
    add_credential,
    make_user,
)

S = OnboardingState

HEALTH_QUESTION = "Any injuries or health issues I should know about?"
GOAL_QUESTION = "What's your goal? One line is enough"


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


async def _profile(db: AsyncSession, user: User) -> Profile:
    profile = await db.get(Profile, user.id)
    assert profile is not None
    await db.refresh(profile)
    return profile


async def _with_goal(db: AsyncSession, user: User) -> Goal:
    goal = await goals_domain.create_proposed(
        db, user.id, "10 km under 50 min", GoalAssessment.model_validate(ASSESSMENT)
    )
    return await goals_domain.accept(db, user.id, goal.id, use_adjusted=False)


async def _count(db: AsyncSession, model: type[object], user: User) -> int:
    column = model.user_id  # type: ignore[attr-defined]
    return int(await db.scalar(select(func.count()).where(column == user.id)) or 0)


# --- /start ---------------------------------------------------------------------------------


async def test_start_without_key_shows_connect_button_and_no_question(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    await harness.send("/start", lang="ru-RU")
    user = await harness.user()
    assert user.language is Language.RU
    assert (user.onboarding_state, user.onboarding_step) == (S.NEW, None)
    [message] = harness.sent()
    assert len(message.text.splitlines()) <= 3
    assert "не врач" in message.text
    assert "?" not in message.text
    [button] = harness.buttons(message)
    assert button.web_app is not None
    assert button.web_app.url == "https://mini-app.test/#/connect"
    assert harness.callbacks(message) == []
    assert fake_llm.calls == []


async def test_start_with_key_invites_to_write(harness: BotHarness) -> None:
    await make_user(harness.db, state=S.NEW)
    await harness.send("/start")
    assert (await harness.user()).onboarding_state is S.CHATTING
    [message] = harness.sent()
    assert len(message.text.splitlines()) <= 3
    assert "Just write to me" in message.text
    assert harness.buttons(message) == []


async def test_user_row_is_reused_on_second_start(harness: BotHarness, db: AsyncSession) -> None:
    await harness.send("/start")
    await harness.send("/start")
    count = len(list(await db.scalars(select(User).where(User.telegram_id == ALLOWED_ID))))
    assert count == 1


# --- no key ---------------------------------------------------------------------------------


async def test_text_without_key_replies_with_connect_button(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    await harness.send("/start")
    harness.clear()
    await harness.send("I want to run a marathon")
    user = await harness.user()
    assert (user.onboarding_state, user.onboarding_step) == (S.NEW, None)
    [message] = harness.sent()
    assert "OpenAI key" in message.text
    [button] = harness.buttons(message)
    assert button.web_app is not None
    assert button.web_app.url == "https://mini-app.test/#/connect"
    assert fake_llm.calls == []


async def test_document_waits_for_the_key_and_is_released_on_first_chat(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.NEW, openai=False)
    harness.db.add(Profile(user_id=user.id, data={}, health_enc={"injuries": "knee"}))
    await harness.db.flush()
    await harness.send_document("report.pdf", b"%PDF-1.4 test")
    job = await harness.db.scalar(select(Job).where(Job.kind == JobKind.DOCUMENT))
    assert job is not None
    assert job.payload["deferred"] is True
    assert job.run_after > datetime.now(UTC) + dt.timedelta(days=29)
    assert "once your OpenAI key is connected" in harness.last_text()

    await add_credential(harness.db, user, Provider.OPENAI)
    fake_llm.respond(Purpose.CHAT_REPLY, chat_json("Hi."))
    await harness.send("hi")
    await harness.db.refresh(user)
    await harness.db.refresh(job)
    assert user.onboarding_state is S.CHATTING
    assert job.run_after <= datetime.now(UTC)
    kinds = set(await harness.db.scalars(select(Job.kind).where(Job.user_id == user.id)))
    assert JobKind.CONSTRAINTS_EXTRACT in kinds
    assert harness.last_text() == "Hi."


async def test_onboarding_advance_job_moves_new_to_chatting(db: AsyncSession) -> None:
    user = await make_user(db, state=S.NEW)
    notifier = FakeNotifier()
    job = Job(kind=JobKind.ONBOARDING_ADVANCE, user_id=user.id, payload={})
    db.add(job)
    await db.flush()
    await handle_onboarding_advance(JobContext(notifier=notifier), db, job)
    assert user.onboarding_state is S.CHATTING
    [message] = notifier.to(ALLOWED_ID)
    assert message.text.startswith("OpenAI key connected.")
    assert "?" not in message.text
    # No health text → no constraint extraction job.
    assert await db.scalar(select(Job).where(Job.kind == JobKind.CONSTRAINTS_EXTRACT)) is None

    # Second delivery (or the user wrote first): no-op, no message.
    await handle_onboarding_advance(JobContext(notifier=notifier), db, job)
    assert len(notifier.sent) == 1


async def test_onboarding_advance_job_without_key_is_noop(db: AsyncSession) -> None:
    user = await make_user(db, state=S.NEW, openai=False)
    notifier = FakeNotifier()
    job = Job(kind=JobKind.ONBOARDING_ADVANCE, user_id=user.id, payload={})
    db.add(job)
    await db.flush()
    await handle_onboarding_advance(JobContext(notifier=notifier), db, job)
    assert user.onboarding_state is S.NEW
    assert notifier.sent == []


# --- chat → profile -------------------------------------------------------------------------


async def test_chat_merges_profile_updates_and_encrypts_health(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        chat_json(
            "Zone 2 means you can still talk.",
            profile_updates=updates(
                age=34,
                height_cm=1.8,  # metres → cm
                weight_kg=900,  # out of range: dropped
                sports=["Running", "бег", "padel"],
                availability_days=["sat", "mon"],
                weekly_volume_km=30,
                injuries="Old knee injury, 2023, fine now",
            ),
        ),
    )
    await harness.send("I'm 34, 1.80, run 30 km a week on Mon and Sat. Old knee injury. What's Z2?")
    assert harness.texts() == ["Zone 2 means you can still talk."]

    profile = await _profile(harness.db, user)
    assert profile.data["age"] == 34
    assert profile.data["height_cm"] == 180.0
    assert "weight_kg" not in profile.data
    assert profile.data["sports"] == ["running", "padel"]
    assert profile.data["availability"] == {"days": ["mon", "sat"]}
    assert profile.data["weekly_volume"] == {"hours": None, "km": 30.0}
    assert profile.health_enc == {"injuries": "Old knee injury, 2023, fine now"}
    raw = await harness.db.scalar(
        text("SELECT health_enc FROM profiles WHERE user_id = :id"), {"id": user.id}
    )
    assert raw is not None
    assert "knee" not in str(raw)  # stored encrypted
    jobs = list(await harness.db.scalars(select(Job).where(Job.user_id == user.id)))
    assert [j.kind for j in jobs] == [JobKind.CONSTRAINTS_EXTRACT]
    assert not (await harness.user()).training_hold


async def test_red_flag_in_extracted_health_sets_hold_and_replaces_reply(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        chat_json(
            "Try intervals tomorrow.",
            profile_updates=updates(health_issues="fainted twice during runs"),
        ),
    )
    await harness.send("last month I had two episodes on the track")
    await harness.db.refresh(user)
    assert user.training_hold
    assert "Stop training" in harness.last_text()
    assert "intervals" not in harness.last_text()
    assert harness.callbacks() == ["hold:clear"]
    assert await _count(harness.db, SafetyEvent, user) == 1
    assert await harness.db.scalar(select(Job).where(Job.user_id == user.id)) is None


async def test_red_flag_in_chat_never_reaches_the_llm(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    await make_user(harness.db, state=S.CHATTING)
    await harness.send("I get chest pain when I run")
    user = await harness.user()
    assert user.training_hold
    assert fake_llm.calls == []
    assert harness.callbacks() == ["hold:clear"]


async def test_chat_prompt_lists_what_was_asked_and_declined(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        chat_json(
            "Run easy. How many km a week do you run now?",
            asked_topic="weekly_volume",
            declined_topics=["weight_kg"],
            mentioned_garmin=True,
        ),
        chat_json("OK."),
    )
    await harness.send("How fast should my easy runs be? I don't want to share my weight")
    await harness.send("thanks")
    first, second = fake_llm.calls_for(Purpose.CHAT_REPLY)
    assert "Garmin: not connected; not suggested yet." in first.messages[0].content
    system = second.messages[0].content
    assert "Already asked (don't ask again): weekly_volume." in system
    assert "Declined (never ask): weight_kg." in system
    assert "already suggested, don't suggest it again" in system
    assert "ONE short follow-up question" in system
    assert "Health status: unknown." in system
    profile = await _profile(harness.db, user)
    assert profile.data["skipped"] == ["weight_kg"]


# --- plan inline ----------------------------------------------------------------------------


async def test_wants_plan_without_goal_asks_for_it_once(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    wants = chat_json("Sure.", intent="wants_plan")
    fake_llm.respond(Purpose.CHAT_REPLY, wants)
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json())

    await harness.send("make me a plan")
    assert harness.texts()[-2:] == ["Sure.", harness.last_text()]
    assert harness.last_text().startswith(GOAL_QUESTION)
    assert harness.last_text().count("?") == 1
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE) == []

    # Asked once: the next plan request moves on (health is asked once too), never the goal.
    harness.clear()
    await harness.send("no goal, just a plan")
    assert GOAL_QUESTION not in " ".join(harness.texts())
    assert harness.last_text().startswith(HEALTH_QUESTION)
    await harness.send("none")
    call = fake_llm.calls_for(Purpose.PLAN_GENERATE)[-1]
    assert prompts.NO_GOAL_NOTE in call.messages[0].content
    assert harness.callbacks()[:2][1] == "ob:pc"
    assert (await harness.user()).onboarding_state is S.CHATTING
    assert user.onboarding_step is None


async def test_wants_plan_with_goal_asks_health_once_then_plans_after_none(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    await _with_goal(harness.db, user)
    fake_llm.respond(
        Purpose.CHAT_REPLY, chat_json("On it.", intent="wants_plan"), chat_json("Fine.")
    )
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json("First"))

    await harness.send("Can you build my plan?")
    assert harness.last_text() == (
        "Any injuries or health issues I should know about? Or say “none”."
    )
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE) == []

    await harness.send("None.")
    assert len(fake_llm.calls_for(Purpose.CHAT_REPLY)) == 1  # "none" needs no LLM call
    [call] = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    assert prompts.HEALTH_NONE_NOTE in call.messages[0].content
    plan = await harness.db.scalar(select(PlanRow).where(PlanRow.user_id == user.id))
    assert plan is not None
    assert harness.callbacks()[:2] == [f"ob:pa:{plan.id}", "ob:pc"]
    assert "ex:goblet_squat" in harness.callbacks()
    profile = await _profile(harness.db, user)
    assert profile.health_enc == {"injuries": "none", "health_issues": "none"}
    assert profile.meta.get("pending") is None

    # Both the question and the answer are in the coach's chat history.
    await harness.send("ok")
    history = [m.content for m in fake_llm.calls_for(Purpose.CHAT_REPLY)[-1].messages[1:]]
    assert any(HEALTH_QUESTION in text for text in history)
    assert "None." in history

    await harness.press(f"ob:pa:{plan.id}")
    await harness.db.refresh(user)
    await harness.db.refresh(plan)
    assert user.onboarding_state is S.ACTIVE
    assert plan.status is PlanStatus.ACTIVE
    assert "Plan accepted" in harness.last_text()


async def test_declined_health_question_is_never_asked_again(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    await _with_goal(harness.db, user)
    fake_llm.respond(Purpose.CHAT_REPLY, chat_json("Sure.", intent="wants_plan"))
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json("First"), plan_json("Second"))

    await harness.send("plan please")
    assert harness.last_text().startswith(HEALTH_QUESTION)
    await harness.send("skip")
    [first] = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    assert prompts.HEALTH_UNKNOWN_NOTE in first.messages[0].content
    profile = await _profile(harness.db, user)
    assert set(profile.data["skipped"]) == {"injuries", "health_issues"}

    harness.clear()
    await harness.send("make me a new plan")
    texts = " ".join(harness.texts())
    assert HEALTH_QUESTION not in texts
    assert len(fake_llm.calls_for(Purpose.PLAN_GENERATE)) == 2
    assert "Second" in harness.last_text()
    system = fake_llm.calls_for(Purpose.CHAT_REPLY)[-1].messages[0].content
    assert "Health status: declined." in system


async def test_unrelated_answer_to_health_question_drops_the_pending_plan(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    await _with_goal(harness.db, user)
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        chat_json("Sure.", intent="wants_plan"),
        chat_json("Sleep 8 hours."),
        chat_json("Here we go.", intent="wants_plan"),
    )
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json())
    await harness.send("plan please")
    await harness.send("how much should I sleep?")
    assert harness.last_text() == "Sleep 8 hours."
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE) == []
    await harness.send("ok, the plan now")
    [call] = fake_llm.calls_for(Purpose.PLAN_GENERATE)  # no second health question
    assert prompts.HEALTH_UNKNOWN_NOTE in call.messages[0].content


async def test_health_facts_in_the_answer_go_straight_to_the_plan(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    await _with_goal(harness.db, user)
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        chat_json("Sure.", intent="wants_plan"),
        chat_json("Noted.", profile_updates=updates(injuries="sore left Achilles")),
    )
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json())
    await harness.send("plan please")
    await harness.send("my left Achilles is a bit sore")
    [call] = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    assert prompts.HEALTH_UNKNOWN_NOTE not in call.messages[0].content
    assert "Achilles" in call.messages[0].content  # health note in the context
    assert harness.callbacks()[0].startswith("ob:pa:")


async def test_sets_goal_then_accept_adjusted_then_change_then_accept(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    harness.db.add(Profile(user_id=user.id, data={}, health_enc={"injuries": "none"}))
    await harness.db.flush()
    fake_llm.respond(Purpose.CHAT_REPLY, chat_json("Let me check that.", intent="sets_goal"))
    fake_llm.respond(Purpose.GOAL_ASSESSMENT, ASSESSMENT)
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json("First"), plan_json("Second"))

    await harness.send("Marathon in 3 hours")
    goal = await harness.db.scalar(select(Goal).where(Goal.user_id == user.id))
    assert goal is not None
    assert harness.callbacks() == [f"ob:ga:{goal.id}", f"ob:gk:{goal.id}", "ob:gr"]
    assert "Half marathon in 1:50" in harness.last_text()
    assert fake_llm.calls_for(Purpose.GOAL_ASSESSMENT)[0].messages[-1].content == (
        "Marathon in 3 hours"
    )

    await harness.press(f"ob:ga:{goal.id}")
    await harness.db.refresh(goal)
    assert goal.status is GoalStatus.ACTIVE
    assert goal.target["distance_km"] == 21.1
    first = await harness.db.scalar(select(PlanRow).where(PlanRow.user_id == user.id))
    assert first is not None
    assert harness.callbacks()[:2] == [f"ob:pa:{first.id}", "ob:pc"]
    assert "First" in harness.last_text()
    assert (await harness.user()).onboarding_state is S.CHATTING

    await harness.press("ob:pc")
    assert "What should I change?" in harness.last_text()
    await harness.send("No runs on Monday")
    calls = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    assert len(calls) == 2
    assert calls[-1].messages[-1].content == "No runs on Monday"
    await harness.db.refresh(first)
    assert first.status is PlanStatus.SUPERSEDED
    second = await harness.db.scalar(
        select(PlanRow).where(PlanRow.user_id == user.id, PlanRow.status == PlanStatus.PROPOSED)
    )
    assert second is not None
    assert "Second" in harness.last_text()

    await harness.press(f"ob:pa:{first.id}")
    assert "no longer pending" in harness.last_text()
    await harness.press(f"ob:pa:{second.id}")
    await harness.db.refresh(user)
    assert user.onboarding_state is S.ACTIVE
    await harness.send("/plan")
    assert harness.callbacks()[-1] == "ob:pc"


async def test_keep_mine_and_rephrase(harness: BotHarness, fake_llm: FakeLLM) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    harness.db.add(Profile(user_id=user.id, data={}, health_enc={"injuries": "none"}))
    goal = await goals_domain.create_proposed(
        harness.db, user.id, "Marathon in 3 hours", GoalAssessment.model_validate(ASSESSMENT)
    )
    await harness.press("ob:gr")
    await harness.db.refresh(user)
    assert user.onboarding_step == "goal"
    assert "again" in harness.last_text()

    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json())
    await harness.press(f"ob:gk:{goal.id}")
    await harness.db.refresh(goal)
    assert goal.status is GoalStatus.ACTIVE
    assert goal.target["distance_km"] == 42.2
    assert harness.callbacks()[0].startswith("ob:pa:")


async def test_plan_change_intent_regenerates_for_an_active_user(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    user = await make_user(harness.db)
    plan = await plans_service.save_proposed(
        harness.db, user.id, PlanBody.model_validate(plan_json()), goal_id=None
    )
    await plans_service.accept(harness.db, user.id, plan.id)
    fake_llm.respond(Purpose.CHAT_REPLY, chat_json("Updating it.", intent="plan_change"))
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json("Changed"))
    await harness.send("No strength on Tuesdays please")
    [call] = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    assert call.messages[-1].content == "No strength on Tuesdays please"
    assert "Changed" in harness.last_text()
    assert harness.callbacks()[0].startswith("ob:pa:")
    assert (await harness.user()).onboarding_state is S.ACTIVE  # current plan keeps running


async def test_goal_command_and_cancel(harness: BotHarness, fake_llm: FakeLLM) -> None:
    user = await make_user(harness.db, state=S.ACTIVE)
    plan = await plans_service.save_proposed(
        harness.db, user.id, PlanBody.model_validate(plan_json()), goal_id=None
    )
    await plans_service.accept(harness.db, user.id, plan.id)
    await harness.send("/goal")
    await harness.db.refresh(user)
    assert user.onboarding_step == "goal"
    assert harness.callbacks() == ["ob:px"]
    await harness.press("ob:px")
    await harness.db.refresh(user)
    assert (user.onboarding_state, user.onboarding_step) == (S.ACTIVE, None)
    assert "current plan stays" in harness.last_text()


async def test_goal_command_without_key_points_to_connect(harness: BotHarness) -> None:
    await make_user(harness.db, state=S.NEW, openai=False)
    await harness.send("/goal")
    assert (await harness.user()).onboarding_step is None
    assert "OpenAI key" in harness.last_text()


async def test_goal_text_red_flag_never_reaches_the_llm(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    await make_user(harness.db, state=S.CHATTING, step="goal")
    await harness.send("I want a marathon but I have chest pain on runs")
    user = await harness.user()
    assert user.training_hold
    assert fake_llm.calls == []
    assert harness.callbacks() == ["hold:clear"]


async def test_plan_generation_failure_offers_retry(harness: BotHarness, fake_llm: FakeLLM) -> None:
    user = await make_user(harness.db, state=S.CHATTING)
    fake_llm.respond(Purpose.PLAN_GENERATE, LLMUnavailable("down"), plan_json())
    await harness.press("ob:pr")
    assert "ob:pr" in harness.callbacks()
    await harness.press("ob:pr")
    assert harness.callbacks()[0].startswith("ob:pa:")
    await harness.db.refresh(user)
    assert user.onboarding_state is S.CHATTING


async def test_pending_health_question_survives_restart(
    harness: BotHarness, db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db, state=S.CHATTING)
    await _with_goal(db, user)
    fake_llm.respond(Purpose.CHAT_REPLY, chat_json("Sure.", intent="wants_plan"))
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json())
    await harness.send("plan please")
    assert harness.last_text().startswith(HEALTH_QUESTION)

    @asynccontextmanager
    async def factory() -> AsyncIterator[AsyncSession]:
        yield db

    # A new dispatcher = a restarted bot process; the pending plan comes from the DB.
    harness.dp = build_dispatcher(factory)
    await harness.send("no")
    assert len(fake_llm.calls_for(Purpose.PLAN_GENERATE)) == 1
    assert harness.callbacks()[0].startswith("ob:pa:")
