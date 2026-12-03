"""Tone requirement (design 5.4): every LLM call carries the system prompt with the
"concrete, numbers, one short why, no filler" instruction and the user's language, and the
HARD constraints block; a training hold adds the no-prescription rule.

Runs every coach path once through FakeLLM and inspects the recorded messages, so a new
code path that builds its own prompt without `_system(user)` fails here.
"""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import prompts, service
from app.db.models import (
    Activity,
    ActivitySource,
    ConstraintKind,
    Language,
    Profile,
)
from app.llm.base import Purpose
from app.llm.fake import FakeLLM
from tests.integration.test_coach_service import (
    NOW,
    TODAY,
    _document,
    add_constraint,
    make_user,
    plan_json,
    session_json,
)

ANSWERS = {
    Purpose.CHAT_REPLY: {"reply": "ok", "checkin": None, "plan_change_request": False},
    Purpose.GOAL_ASSESSMENT: {
        "sport": "running",
        "target": {"distance_km": 10, "target_time_s": 3000, "event_date": None, "metric": None},
        "realistic": True,
        "reason": "ok",
        "adjusted_target": None,
        "adjusted_description": None,
    },
    Purpose.PLAN_ADJUST_DAY: session_json(TODAY),
    Purpose.MORNING: "morning",
    Purpose.REVIEW: "review",
    Purpose.WEEKLY: "weekly",
    Purpose.EXERCISE_EXPLAIN: {
        "how_to": "x",
        "sets_reps": "3x10",
        "cues": [],
        "mistakes": [],
        "easier": "e",
        "harder": "h",
    },
    Purpose.DOC_EXTRACT: {"summary": "s", "conditions": [], "constraints": [], "red_flags": []},
    Purpose.CONSTRAINTS_EXTRACT: {"items": []},
}


async def _run_every_path(db: AsyncSession, fake_llm: FakeLLM, lang: Language, hold: bool) -> None:
    user = await make_user(db, lang=lang)
    user.training_hold = hold
    await add_constraint(db, user, ConstraintKind.MAX_HR_ZONE, {"zone": 2})
    db.add(Profile(user_id=user.id, data={}, health_enc={"injuries": "left knee, 2019"}))
    activity = Activity(
        user_id=user.id,
        source=ActivitySource.GARMIN,
        external_id="a1",
        start_time=datetime(2026, 12, 6, 7, tzinfo=UTC),
        sport="running",
        duration_s=1800,
        distance_m=5000,
    )
    db.add(activity)
    await db.flush()
    for purpose, answer in ANSWERS.items():
        fake_llm.respond(purpose, answer)
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json([session_json(TODAY + dt.timedelta(days=1))]))

    await service.chat_reply(db, user, "How was my week?", now=NOW)
    await service.submit_checkin(db, user, "legs are heavy", now=NOW)
    await service.assess_goal(db, user, "10k in 50 minutes", now=NOW)
    await service.generate_plan(db, user, now=NOW)  # blocked before the LLM when on hold
    await service.morning_message(db, user, day=TODAY)  # blocked before the LLM when on hold
    await service.review_message(db, user, activity.id)
    await service.weekly_message(db, user, day=TODAY)  # stats-only reminder when on hold
    await service.explain_exercise(db, user, "goblet_squat", name="Goblet squat")
    doc = await _document(db, user, "note.txt", "text/plain")
    await service.process_document(db, user, doc.id, b"Cleared for easy running.")
    await service.extract_profile_constraints(db, user)


@pytest.mark.parametrize(
    ("lang", "language_name"), [(Language.EN, "English"), (Language.RU, "Russian")]
)
async def test_every_llm_call_has_tone_language_and_constraints(
    db: AsyncSession, fake_llm: FakeLLM, lang: Language, language_name: str
) -> None:
    await _run_every_path(db, fake_llm, lang, hold=False)

    called = {c.purpose for c in fake_llm.calls if c.method in ("text", "structured")}
    assert called >= {
        Purpose.CHAT_REPLY,
        Purpose.GOAL_ASSESSMENT,
        Purpose.PLAN_GENERATE,
        Purpose.REVIEW,
        Purpose.WEEKLY,
        Purpose.MORNING,
        Purpose.EXERCISE_EXPLAIN,
        Purpose.DOC_EXTRACT,
        Purpose.CONSTRAINTS_EXTRACT,
    }
    for call in fake_llm.calls:
        if call.method not in ("text", "structured"):
            continue
        system = call.messages[0]
        assert system.role == "system", call.purpose
        content = system.content
        where = f"{call.purpose} ({lang})"
        assert f"reply only in {language_name}" in content, where
        assert "Concrete and to the point" in content, where
        assert 'At most one short "why"' in content, where
        assert "No filler" in content, where
        assert "NOT a doctor" in content, where
        assert "TRAINING HOLD IS ACTIVE" not in content, where


async def test_hold_adds_the_no_prescription_rule_to_every_call(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    await _run_every_path(db, fake_llm, Language.EN, hold=True)
    # chat answers on hold; it is the path that must carry the rule
    chat = fake_llm.calls_for(Purpose.CHAT_REPLY)
    assert chat
    # every call that talks to the athlete about their training carries the rule
    talking = {Purpose.CHAT_REPLY, Purpose.GOAL_ASSESSMENT, Purpose.REVIEW}
    seen = set()
    for call in fake_llm.calls:
        if call.purpose in talking:
            seen.add(call.purpose)
            assert "TRAINING HOLD IS ACTIVE" in call.messages[0].content, call.purpose
    assert seen == talking
    # nothing that prescribes training reached the LLM while on hold
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE) == []
    assert fake_llm.calls_for(Purpose.PLAN_ADJUST_DAY) == []
    assert fake_llm.calls_for(Purpose.MORNING) == []


async def test_hard_constraints_are_in_the_prompt_of_plan_generation(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await add_constraint(db, user, ConstraintKind.MAX_HR_ZONE, {"zone": 2})
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json([session_json(TODAY + dt.timedelta(days=1))]))
    await service.generate_plan(db, user, now=NOW)
    [call] = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    text = "\n".join(m.content for m in call.messages)
    assert "doctor said so" in text  # constraint description, verbatim
    assert "Respect every HARD constraint" in text


def test_every_purpose_has_a_task_instruction_and_prompts_are_english_only_rules() -> None:
    missing = [p for p in Purpose if p not in prompts.TASKS]
    assert missing == []
    for lang in ("en", "ru"):
        text = prompts.system_prompt(lang, hold=False)
        assert "{language}" not in text
        assert "numbers" in text
        assert "never diagnose" in text.lower()
