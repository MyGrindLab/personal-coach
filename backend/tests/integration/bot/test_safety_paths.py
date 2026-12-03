"""Red-flag guard runs BEFORE every LLM path, through the real bot dispatcher (design 5.2/5.3).

Each scenario puts the user in a state where free text would normally reach the LLM (or a
job that calls it), sends a red-flag message in EN or RU, and asserts: zero LLM calls, hold
set, a safety event with rule ids only, the fixed reply with the clear-hold button, and no
job that would call the LLM on that text.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import select

from app.coach import service
from app.db.models import Job, JobKind, OnboardingState, SafetyEvent
from app.llm.base import Purpose
from app.llm.fake import FakeLLM
from tests.integration.bot.conftest import BotHarness, make_user

S = OnboardingState

EN = "I get chest pain when I run"
RU = "Вчера потерял сознание после пробежки"


async def _active(h: BotHarness) -> None:
    await make_user(h.db)


async def _checkin(h: BotHarness) -> None:
    await make_user(h.db)
    await h.send("/checkin")
    h.clear()


async def _goal(h: BotHarness) -> None:
    await make_user(h.db, state=S.GOAL)


async def _goal_confirm(h: BotHarness) -> None:
    await make_user(h.db, state=S.GOAL_CONFIRM)


async def _plan_proposed(h: BotHarness) -> None:
    await make_user(h.db, state=S.PLAN_PROPOSED)


async def _edit_health(h: BotHarness) -> None:
    await make_user(h.db)
    await h.press("pe:injuries")
    h.clear()


def _health(key: str) -> Callable[[BotHarness], Awaitable[None]]:
    async def setup(h: BotHarness) -> None:
        await make_user(h.db, state=S.HEALTH, step=key, openai=False)

    return setup


SCENARIOS = {
    "active_chat": _active,
    "checkin": _checkin,
    "goal": _goal,
    "goal_confirm": _goal_confirm,
    "plan_change_request": _plan_proposed,
    "profile_edit_health": _edit_health,
    "interview_injuries": _health("injuries"),
    "interview_health_issues": _health("health_issues"),
    "interview_medications": _health("medications"),
    "interview_preferences": _health("preferences"),
}


@pytest.mark.parametrize("text", [EN, RU], ids=["en", "ru"])
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
async def test_red_flag_never_reaches_the_llm(
    harness: BotHarness, fake_llm: FakeLLM, scenario: str, text: str
) -> None:
    await SCENARIOS[scenario](harness)
    await harness.send(text)

    assert fake_llm.calls == []
    user = await harness.user()
    assert user.training_hold
    events = list(
        await harness.db.scalars(select(SafetyEvent).where(SafetyEvent.user_id == user.id))
    )
    assert len(events) == 1
    assert all(isinstance(m, str) and len(m) < 30 for m in events[0].matched)  # rule ids only
    assert "hold:clear" in harness.all_callbacks()
    # A health edit may enqueue constraint extraction; that job re-runs the guard on the
    # stored health text, so it must not reach the LLM either.
    jobs = list(
        await harness.db.scalars(select(Job).where(Job.kind == JobKind.CONSTRAINTS_EXTRACT))
    )
    for _ in jobs:
        outcome = await service.extract_profile_constraints(harness.db, user)
        assert outcome.message.status is service.Status.SAFETY
    assert fake_llm.calls == []


async def test_hold_survives_followup_and_chat_prompt_forbids_prescriptions(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    await make_user(harness.db)
    await harness.send(EN)
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        {"reply": "Training is paused.", "checkin": None, "plan_change_request": True},
    )
    harness.clear()
    await harness.send("what should I do tomorrow?")
    [call] = fake_llm.calls_for(Purpose.CHAT_REPLY)
    assert "Do not prescribe any training" in call.messages[0].content
    # No "change the plan" button is offered while on hold.
    assert "ob:pc" not in harness.all_callbacks()
    assert (await harness.user()).training_hold


async def test_hold_blocks_plan_commands_and_scheduled_text(
    harness: BotHarness, fake_llm: FakeLLM
) -> None:
    await make_user(harness.db)
    await harness.send(EN)
    harness.clear()
    for command in ("/today", "/plan"):
        await harness.send(command)
        assert "hold:clear" in harness.callbacks()
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE) == []
    assert fake_llm.calls_for(Purpose.MORNING) == []
