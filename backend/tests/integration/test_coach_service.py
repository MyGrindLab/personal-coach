"""Coach service on the test DB with FakeLLM: safety, goal, plan, explanations, documents."""

from __future__ import annotations

import datetime as dt
import io
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import service
from app.coach.jobs import handle_constraints_extract, handle_document
from app.coach.service import FailureReason, Status
from app.db.models import (
    Checkin,
    ConstraintKind,
    ConstraintSource,
    Credential,
    CredentialStatus,
    DailyMetric,
    Document,
    DocumentStatus,
    ExerciseExplanation,
    Goal,
    GoalStatus,
    HealthConstraint,
    Job,
    JobKind,
    Language,
    Message,
    PlanSession,
    PlanStatus,
    Profile,
    Provider,
    SafetyEvent,
    SessionStatus,
    User,
)
from app.domain import goals as goals_domain
from app.domain.plans import service as plans_service
from app.jobs.handlers import JobContext, load_handlers
from app.llm.base import LLMAuthError, LLMQuotaError, LLMRefusal, Purpose
from app.llm.fake import FakeLLM
from app.notify.fake import FakeNotifier
from tests.chat import chat_json

CHAT_EXTRA = {k: v for k, v in chat_json().items() if k not in ("reply", "checkin")}
NOW = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)  # Monday
TODAY = NOW.date()


async def make_user(
    db: AsyncSession,
    *,
    lang: Language = Language.EN,
    with_key: bool = True,
    telegram_id: int = 9101,
) -> User:
    user = User(telegram_id=telegram_id, language=lang, timezone="UTC")
    db.add(user)
    await db.flush()
    if with_key:
        db.add(
            Credential(
                user_id=user.id,
                provider=Provider.OPENAI,
                secret_enc="sk-test-0000",
                last4="0000",
                status=CredentialStatus.VALID,
                meta={},
            )
        )
        await db.flush()
    return user


async def add_constraint(
    db: AsyncSession, user: User, kind: ConstraintKind, value: dict[str, Any]
) -> None:
    db.add(
        HealthConstraint(
            user_id=user.id,
            kind=kind,
            value=value,
            source=ConstraintSource.MANUAL,
            description_enc="doctor said so",
        )
    )
    await db.flush()


def session_json(
    day: dt.date,
    *,
    type_: str = "easy",
    zone: int | None = 2,
    rpe: int | None = 4,
    exercises: list[dict[str, Any]] | None = None,
    sport: str = "cycling",
) -> dict[str, Any]:
    return {
        "date": day.isoformat(),
        "sport": sport,
        "type": type_,
        "title": f"{type_} ride",
        "duration_min": 45,
        "intensity": {"hr_zone": zone, "pace_min_km": None, "rpe": rpe},
        "blocks": [
            {"kind": "main", "description": "steady", "repeats": None, "exercises": exercises or []}
        ],
        "why": "base",
    }


def plan_json(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "title": "Base block",
        "rationale": "Build aerobic base",
        "phases": [{"name": "Base", "weeks": 4, "focus": "aerobic"}],
        "weeks": [
            {
                "index": 1,
                "start_date": (TODAY + dt.timedelta(days=1)).isoformat(),
                "focus": "easy",
                "sessions": sessions,
            }
        ],
    }


SQUAT = {
    "exercise_key": "goblet_squat",
    "name": "Goblet squat",
    "sets": 3,
    "reps": 10,
    "duration_s": None,
    "rest_s": 60,
    "load_hint": "16 kg",
    "tags": [],
}


# --- safety ------------------------------------------------------------------------


async def test_red_flag_in_chat_sets_hold_without_llm_call(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db, lang=Language.RU)
    outcome = await service.chat_reply(db, user, "Вчера была боль в груди на интервалах", now=NOW)
    assert outcome.message.status is Status.SAFETY
    assert "врачу" in outcome.message.text
    assert outcome.message.buttons
    assert outcome.message.buttons[0][0].callback_data == "hold:clear"
    assert fake_llm.calls == []
    assert user.training_hold is True
    assert user.training_hold_reason == "red_flag:chest_pain"
    event = await db.scalar(select(SafetyEvent).where(SafetyEvent.user_id == user.id))
    assert event is not None
    assert event.matched == ["chest_pain"]

    cleared = await service.clear_hold(db, user)
    assert user.training_hold is False
    assert "снята" in cleared.text


async def test_red_flag_checkin_is_stored_flagged(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    outcome = await service.submit_checkin(db, user, "I fainted after the run", now=NOW)
    assert outcome.message.status is Status.SAFETY
    assert outcome.checkin is not None
    assert outcome.checkin.red_flag
    assert fake_llm.calls == []


async def test_hold_blocks_plans_but_chat_still_answers(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    user.training_hold = True
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        {
            "reply": "Paused until a doctor clears you.",
            "checkin": None,
            **CHAT_EXTRA,
        },
    )
    chat = await service.chat_reply(db, user, "What should I do today?", now=NOW)
    assert chat.message.status is Status.OK
    [call] = fake_llm.calls_for(Purpose.CHAT_REPLY)
    assert "TRAINING HOLD IS ACTIVE" in call.messages[0].content
    assert (await service.morning_message(db, user, day=TODAY)).status is Status.HOLD
    assert (await service.generate_plan(db, user, now=NOW)).message.status is Status.HOLD
    assert fake_llm.calls_for(Purpose.PLAN_GENERATE) == []


# --- chat / check-in / degraded ----------------------------------------------------


async def test_chat_reply_saves_checkin_and_messages(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await add_constraint(db, user, ConstraintKind.MAX_HR_ZONE, {"zone": 2})
    fake_llm.respond(
        Purpose.CHAT_REPLY,
        {
            "reply": "Easy 30 min, zone 2.",
            "checkin": {
                "fatigue": 7,
                "soreness": None,
                "mood": None,
                "sleep_quality": 4,
                "pain_locations": [],
            },
            **CHAT_EXTRA,
        },
    )
    outcome = await service.chat_reply(db, user, "Tired, slept badly", now=NOW)
    assert outcome.message.text == "Easy 30 min, zone 2."
    assert outcome.checkin is not None
    assert outcome.checkin.parsed["fatigue"] == 7
    [call] = fake_llm.calls
    system = call.messages[0].content
    assert "max HR zone 2 — doctor said so" in system
    assert "NOT a doctor" in system
    assert call.messages[-1].content == "Tired, slept badly"
    count = await db.scalar(
        select(func.count()).select_from(Message).where(Message.user_id == user.id)
    )
    assert count == 2


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (LLMAuthError("bad"), FailureReason.KEY_INVALID),
        (LLMQuotaError("quota"), FailureReason.QUOTA),
    ],
)
async def test_auth_and_quota_errors_mark_key_invalid(
    db: AsyncSession, fake_llm: FakeLLM, error: Exception, reason: FailureReason
) -> None:
    user = await make_user(db)
    fake_llm.respond(Purpose.CHAT_REPLY, error)
    outcome = await service.chat_reply(db, user, "hi", now=NOW)
    assert outcome.message.status is Status.DEGRADED
    assert outcome.message.degraded_reason is reason
    credential = await db.get(Credential, (user.id, Provider.OPENAI))
    assert credential is not None
    assert credential.status is CredentialStatus.INVALID


async def test_missing_key_gives_fallback_text(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db, with_key=False)
    outcome = await service.chat_reply(db, user, "hi", now=NOW)
    assert outcome.message.degraded_reason is FailureReason.NO_KEY
    assert "OpenAI key" in outcome.message.text
    checkin = await service.submit_checkin(db, user, "fatigue 5", now=NOW)
    assert checkin.checkin is not None
    assert checkin.checkin.parsed is None
    assert "Check-in saved" in checkin.message.text


async def test_morning_degrades_to_deterministic_template(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    db.add(DailyMetric(user_id=user.id, date=TODAY, sleep_s=7 * 3600, bb_max=80))
    plan = await plans_service.save_proposed(
        db,
        user.id,
        _plan([session_json(TODAY, exercises=[SQUAT], sport="strength", type_="strength")]),
        goal_id=None,
    )
    await plans_service.accept(db, user.id, plan.id)
    fake_llm.respond(Purpose.MORNING, LLMAuthError("revoked"))
    message = await service.morning_message(db, user, day=TODAY)
    assert message.status is Status.DEGRADED
    assert "Readiness" in message.text
    assert "strength ride" in message.text
    assert "stopped working" in message.text
    assert message.buttons is not None
    assert message.buttons[0][0].callback_data == "ex:goblet_squat"


def _plan(sessions: list[dict[str, Any]]) -> Any:
    from app.domain.plans.schema import Plan

    return Plan.model_validate(plan_json(sessions))


# --- goal --------------------------------------------------------------------------


async def test_assess_goal_unrealistic_and_accept_adjusted(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    fake_llm.respond(
        Purpose.GOAL_ASSESSMENT,
        {
            "sport": "running",
            "target": {
                "distance_km": 42.2,
                "target_time_s": 3 * 3600,
                "event_date": "2027-03-01",
                "metric": None,
            },
            "realistic": False,
            "reason": "12 weeks from 15 km/week is too short for sub-3.",
            "adjusted_target": {
                "distance_km": 21.1,
                "target_time_s": 6600,
                "event_date": "2027-03-01",
                "metric": None,
            },
            "adjusted_description": "Half marathon in 1:50",
        },
    )
    outcome = await service.assess_goal(db, user, "Marathon sub-3 in March", now=NOW)
    assert outcome.goal is not None
    assert outcome.goal.status is GoalStatus.PROPOSED
    assert "Not realistic" in outcome.message.text
    assert "Half marathon in 1:50" in outcome.message.text
    goal = await goals_domain.accept(db, user.id, outcome.goal.id, use_adjusted=True)
    assert goal.status is GoalStatus.ACTIVE
    assert goal.target["distance_km"] == 21.1
    assert goal.description == "Half marathon in 1:50"


async def test_keep_mine_and_archive_previous(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    old = Goal(user_id=user.id, status=GoalStatus.ACTIVE, description="old", target={})
    db.add(old)
    await db.flush()
    fake_llm.respond(
        Purpose.GOAL_ASSESSMENT,
        {
            "sport": "cycling",
            "target": {
                "distance_km": 100,
                "target_time_s": None,
                "event_date": None,
                "metric": None,
            },
            "realistic": True,
            "reason": "You ride 150 km/week.",
            "adjusted_target": None,
            "adjusted_description": None,
        },
    )
    outcome = await service.assess_goal(db, user, "Ride 100 km", now=NOW)
    assert outcome.goal is not None
    goal = await goals_domain.accept(db, user.id, outcome.goal.id, use_adjusted=False)
    assert goal.target["distance_km"] == 100
    assert old.status is GoalStatus.ARCHIVED


# --- plan --------------------------------------------------------------------------


async def test_generate_plan_reasks_once_then_replaces(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await add_constraint(db, user, ConstraintKind.MAX_HR_ZONE, {"zone": 2})
    day1, day2 = TODAY + dt.timedelta(days=1), TODAY + dt.timedelta(days=2)
    bad = plan_json([session_json(day1), session_json(day2, type_="interval", zone=4, rpe=8)])
    still_bad = plan_json([session_json(day1), session_json(day2, type_="tempo", zone=3, rpe=7)])
    fake_llm.respond(Purpose.PLAN_GENERATE, bad, still_bad)

    outcome = await service.generate_plan(db, user, now=NOW)

    calls = fake_llm.calls_for(Purpose.PLAN_GENERATE)
    assert len(calls) == 2  # exactly one re-ask
    reask = calls[1].messages[-1].content
    assert "HARD constraints" in reask
    assert "zone: 4 (limit: 2)" in reask
    assert outcome.replaced == 1
    assert outcome.body is not None
    sessions = outcome.body.sessions()
    assert sessions[1].type == "mobility"
    assert "zone 2" in sessions[1].why
    assert outcome.plan is not None
    assert outcome.plan.status is PlanStatus.PROPOSED

    await plans_service.accept(db, user.id, outcome.plan.id)
    rows = await plans_service.sessions_between(db, user.id, day1, day2)
    assert [r.payload["type"] for r in rows] == ["easy", "mobility"]


async def test_generate_plan_fixed_on_reask(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    await add_constraint(db, user, ConstraintKind.AVOID_TAG, {"tag": "jumping"})
    day1 = TODAY + dt.timedelta(days=1)
    jump = {**SQUAT, "exercise_key": "box_jump", "name": "Box jump", "tags": ["jumping"]}
    fake_llm.respond(
        Purpose.PLAN_GENERATE,
        plan_json([session_json(day1, type_="strength", exercises=[jump])]),
        plan_json(
            [
                session_json(day1, type_="strength", exercises=[SQUAT]),
                session_json(TODAY - dt.timedelta(days=3)),
            ]
        ),
    )
    outcome = await service.generate_plan(db, user, now=NOW)
    assert outcome.replaced == 0
    assert outcome.body is not None
    # Sessions outside the plan window are dropped.
    assert [s.date for s in outcome.body.sessions()] == [day1]
    assert outcome.message.buttons is not None


async def test_generate_plan_reask_refusal_still_filters(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    await add_constraint(db, user, ConstraintKind.NO_TRAINING, {})
    day1 = TODAY + dt.timedelta(days=1)
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json([session_json(day1)]), LLMRefusal("no"))
    outcome = await service.generate_plan(db, user, now=NOW)
    assert outcome.body is not None
    assert [s.type for s in outcome.body.sessions()] == ["rest"]


async def test_adjust_today_on_low_readiness(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    plan = await plans_service.save_proposed(
        db, user.id, _plan([session_json(TODAY, type_="interval", zone=4, rpe=8)]), goal_id=None
    )
    await plans_service.accept(db, user.id, plan.id)
    db.add(
        Checkin(
            user_id=user.id,
            local_date=TODAY,
            text_enc="knee hurts",
            parsed={"pain_locations": ["knee"]},
        )
    )
    await db.flush()
    fake_llm.respond(Purpose.PLAN_ADJUST_DAY, LLMAuthError("x")).respond(
        Purpose.MORNING, "Easy day."
    )
    message = await service.morning_message(db, user, day=TODAY)
    # LLM adjust failed → deterministic easier version stored.
    [row] = await plans_service.sessions_on(db, user.id, TODAY)
    assert row.status is SessionStatus.MODIFIED
    assert row.payload["intensity"]["hr_zone"] == 2
    assert message.status in (Status.OK, Status.DEGRADED)


async def test_stored_session_revalidated_against_new_constraint(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    plan = await plans_service.save_proposed(
        db, user.id, _plan([session_json(TODAY, sport="running")]), goal_id=None
    )
    await plans_service.accept(db, user.id, plan.id)
    await add_constraint(db, user, ConstraintKind.NO_IMPACT, {})
    message = await service.today_message(db, user, day=TODAY)
    assert "mobility" in message.text.lower()
    [row] = await plans_service.sessions_on(db, user.id, TODAY)
    assert row.payload["type"] == "mobility"


async def test_plan_next_week(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    plan = await plans_service.save_proposed(
        db, user.id, _plan([session_json(TODAY + dt.timedelta(days=1))]), goal_id=None
    )
    await plans_service.accept(db, user.id, plan.id)
    await add_constraint(db, user, ConstraintKind.MAX_RPE, {"rpe": 5})
    start = TODAY + dt.timedelta(days=7)
    week = {
        "index": 9,
        "start_date": start.isoformat(),
        "focus": "f",
        "sessions": [session_json(start), session_json(start + dt.timedelta(days=2), rpe=9)],
    }
    fake_llm.respond(Purpose.PLAN_GENERATE, week)
    outcome = await service.plan_next_week(db, user, week_start=start)
    assert outcome.status is Status.OK
    assert outcome.replaced == 1
    assert len(outcome.sessions) == 2
    again = await service.plan_next_week(db, user, week_start=start)
    assert again.sessions == []  # idempotent


# --- exercise explanations ---------------------------------------------------------


async def test_explain_exercise_cache_miss_then_hit(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    fake_llm.respond(
        Purpose.EXERCISE_EXPLAIN,
        {
            "how_to": "Hold the kettlebell at the chest, squat between the knees.",
            "sets_reps": "3×10",
            "cues": ["chest up"],
            "mistakes": ["knees cave in"],
            "easier": "box squat",
            "harder": "front squat",
        },
    )
    first = await service.explain_exercise(db, user, "goblet_squat", name="Goblet squat")
    assert "Hold the kettlebell" in first.text
    assert "Easier: box squat" in first.text
    row = await db.get(ExerciseExplanation, ("goblet_squat", "en"))
    assert row is not None
    assert row.content["name"] == "Goblet squat"
    second = await service.explain_exercise(db, user, "goblet_squat")
    assert second.text == first.text
    assert len(fake_llm.calls_for(Purpose.EXERCISE_EXPLAIN)) == 1  # cache hit


# --- documents and constraints -----------------------------------------------------


DOC_EXTRACT = {
    "summary": "Post-op knee, cleared for low-impact exercise up to HR 140.",
    "conditions": ["ACL reconstruction"],
    "constraints": [
        {
            "kind": "no_impact",
            "zone": None,
            "bpm": None,
            "rpe": None,
            "minutes": None,
            "tag": None,
            "exercise_key": None,
            "description": "knee surgery",
        },
        {
            "kind": "max_hr_bpm",
            "zone": None,
            "bpm": 140,
            "rpe": None,
            "minutes": None,
            "tag": None,
            "exercise_key": None,
            "description": "cardiologist",
        },
        {
            "kind": "max_hr_zone",
            "zone": None,
            "bpm": None,
            "rpe": None,
            "minutes": None,
            "tag": None,
            "exercise_key": None,
            "description": "invalid: no zone",
        },
    ],
    "red_flags": [],
}


async def _document(db: AsyncSession, user: User, filename: str, mime: str) -> Document:
    doc = Document(user_id=user.id, filename=filename, mime=mime)
    db.add(doc)
    await db.flush()
    return doc


async def test_text_document_to_constraints(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    doc = await _document(db, user, "note.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, DOC_EXTRACT)
    outcome = await service.process_document(
        db, user, doc.id, "Knee surgery 2024. HR ≤ 140.".encode()
    )
    assert doc.status is DocumentStatus.DONE
    assert doc.text_enc
    assert "Knee surgery" in doc.text_enc
    assert doc.summary_enc == DOC_EXTRACT["summary"]
    assert {c.kind for c in outcome.constraints} == {
        ConstraintKind.NO_IMPACT,
        ConstraintKind.MAX_HR_BPM,
    }
    assert all(
        c.source is ConstraintSource.DOCUMENT and c.document_id == doc.id
        for c in outcome.constraints
    )
    assert "no impact" in outcome.message.text
    # Re-running does not duplicate active constraints.
    again = await service.process_document(db, user, doc.id, b"Knee surgery 2024.")
    assert again.constraints == []


async def test_red_flag_document_adds_no_training(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db, lang=Language.RU)
    doc = await _document(db, user, "ecg.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, {**DOC_EXTRACT, "constraints": []})
    outcome = await service.process_document(
        db, user, doc.id, "Жалобы: перебои в работе сердца, обмороки.".encode()
    )
    assert set(outcome.red_flags) == {"palpitations", "fainting"}
    assert [c.kind for c in outcome.constraints] == [ConstraintKind.NO_TRAINING]
    assert outcome.message.status is Status.SAFETY
    assert "врача" in outcome.message.text
    assert user.training_hold is False  # documents don't block, they add a constraint
    event = await db.scalar(select(SafetyEvent).where(SafetyEvent.user_id == user.id))
    assert event is not None
    assert event.source == "document"


def _pdf_with_text(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


async def test_pdf_and_image_documents(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    fake_llm.respond(Purpose.DOC_EXTRACT, {**DOC_EXTRACT, "constraints": []})
    pdf = await _document(db, user, "report.pdf", "application/pdf")
    await service.process_document(
        db, user, pdf.id, _pdf_with_text("Cleared for running, no restrictions.")
    )
    assert pdf.text_enc is not None
    assert "Cleared for running" in pdf.text_enc
    assert [c.method for c in fake_llm.calls] == ["structured"]

    image = await _document(db, user, "scan.jpg", "image/jpeg")
    fake_llm.calls.clear()
    fake_llm._responses.clear()
    fake_llm.respond(
        Purpose.DOC_EXTRACT, "Max HR 150 per cardiologist", {**DOC_EXTRACT, "constraints": []}
    )
    await service.process_document(db, user, image.id, b"\xff\xd8 fake jpeg")
    assert image.text_enc == "Max HR 150 per cardiologist"
    assert fake_llm.calls[0].method == "image_to_text"


async def test_unsupported_document(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    doc = await _document(db, user, "x.docx", "application/msword")
    outcome = await service.process_document(db, user, doc.id, b"...")
    assert doc.status is DocumentStatus.FAILED
    assert outcome.message.status is Status.DEGRADED


async def test_profile_constraints_replace_previous(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    db.add(Profile(user_id=user.id, data={}, health_enc={"injuries": "lower back disc herniation"}))
    db.add(
        HealthConstraint(
            user_id=user.id,
            kind=ConstraintKind.MAX_RPE,
            value={"rpe": 3},
            source=ConstraintSource.PROFILE,
        )
    )
    await db.flush()
    fake_llm.respond(
        Purpose.CONSTRAINTS_EXTRACT,
        {
            "items": [
                {
                    "kind": "avoid_tag",
                    "zone": None,
                    "bpm": None,
                    "rpe": None,
                    "minutes": None,
                    "tag": "spinal_load",
                    "exercise_key": None,
                    "description": "disc herniation",
                }
            ]
        },
    )
    outcome = await service.extract_profile_constraints(db, user)
    assert [c.kind for c in outcome.constraints] == [ConstraintKind.AVOID_TAG]
    rows = list(
        await db.scalars(select(HealthConstraint).where(HealthConstraint.user_id == user.id))
    )
    assert [r.kind for r in rows] == [ConstraintKind.AVOID_TAG]


async def test_profile_red_flag_blocks_llm(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    db.add(
        Profile(user_id=user.id, data={}, health_enc={"health_issues": "chest pain on exertion"})
    )
    await db.flush()
    outcome = await service.extract_profile_constraints(db, user)
    assert outcome.message.status is Status.SAFETY
    assert user.training_hold
    assert fake_llm.calls == []


# --- job handlers ------------------------------------------------------------------


def test_handlers_registered() -> None:
    registry = load_handlers()
    assert registry[JobKind.DOCUMENT].run is handle_document
    assert registry[JobKind.CONSTRAINTS_EXTRACT].run is handle_constraints_extract


async def test_document_job_creates_row_and_notifies(
    db: AsyncSession, fake_llm: FakeLLM, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    user = await make_user(db)
    path = tmp_path / "abc.txt"
    path.write_text("Knee surgery, avoid impact.")
    job = Job(
        kind=JobKind.DOCUMENT,
        user_id=user.id,
        payload={"path": str(path), "filename": "note.txt", "mime": "text/plain"},
    )
    db.add(job)
    await db.flush()
    fake_llm.respond(Purpose.DOC_EXTRACT, DOC_EXTRACT)
    notifier = FakeNotifier()
    await handle_document(JobContext(notifier=notifier), db, job)
    doc = await db.get(Document, job.payload["document_id"])
    assert doc is not None
    assert doc.status is DocumentStatus.DONE
    assert "processed" in notifier.to(user.telegram_id)[0].text


async def test_plan_session_rows_have_user(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    plan = await plans_service.save_proposed(
        db, user.id, _plan([session_json(TODAY + dt.timedelta(days=1))]), goal_id=None
    )
    await plans_service.accept(db, user.id, plan.id)
    count = await db.scalar(
        select(func.count()).select_from(PlanSession).where(PlanSession.user_id == user.id)
    )
    assert count == 1
