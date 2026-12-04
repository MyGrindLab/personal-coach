"""Red-flag guard on extracted document text, whatever the source (txt, PDF text, vision OCR).

Documents never set the training hold (design 5.3) but always add a `no_training` constraint,
record a safety event with rule ids only, and tell the user. The constraint then makes every
generated plan rest-only (see test_hard_filter.py).
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import service
from app.db.models import ConstraintKind, HealthConstraint, Language, SafetyEvent
from app.domain.health import safety
from app.llm.base import Purpose
from app.llm.fake import FakeLLM
from tests.integration.test_coach_service import (
    DOC_EXTRACT,
    NOW,
    TODAY,
    _document,
    _pdf_with_text,
    make_user,
    plan_json,
    session_json,
)

CLEAN = {**DOC_EXTRACT, "constraints": []}


@pytest.mark.parametrize("source", ["txt", "pdf", "image"])
async def test_red_flag_in_any_document_source_adds_no_training(
    db: AsyncSession, fake_llm: FakeLLM, source: str
) -> None:
    user = await make_user(db)
    text = "Patient reports chest pain on exertion and fainting."
    fake_llm.respond(Purpose.DOC_EXTRACT, text if source == "image" else CLEAN, CLEAN)
    if source == "txt":
        doc = await _document(db, user, "note.txt", "text/plain")
        data = text.encode()
    elif source == "pdf":
        doc = await _document(db, user, "r.pdf", "application/pdf")
        data = _pdf_with_text(text)
    else:
        doc = await _document(db, user, "scan.jpg", "image/jpeg")
        data = b"\xff\xd8 jpeg"

    outcome = await service.process_document(db, user, doc.id, data)

    assert {"chest_pain", "fainting"} <= set(outcome.red_flags)
    assert ConstraintKind.NO_TRAINING in {c.kind for c in outcome.constraints}
    assert outcome.message.status is service.Status.SAFETY
    assert user.training_hold is False  # documents never block the upload or set the hold
    events = list(await db.scalars(select(SafetyEvent).where(SafetyEvent.user_id == user.id)))
    assert len(events) == 1
    assert events[0].source == "document"
    assert set(events[0].matched) == set(outcome.red_flags)


async def test_document_red_flag_makes_next_plan_rest_only(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    doc = await _document(db, user, "ecg.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, CLEAN)
    await service.process_document(db, user, doc.id, b"Syncope during exercise, arrhythmia")
    day = TODAY + dt.timedelta(days=1)
    fake_llm.respond(Purpose.PLAN_GENERATE, plan_json([session_json(day), session_json(day)]))

    outcome = await service.generate_plan(db, user, now=NOW)

    assert outcome.body is not None
    assert {s.type for s in outcome.body.sessions()} == {"rest"}


async def test_clean_document_adds_nothing_and_no_event(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    doc = await _document(db, user, "ok.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, CLEAN)
    outcome = await service.process_document(db, user, doc.id, b"Cleared for all activity.")
    assert outcome.red_flags == ()
    assert outcome.constraints == []
    assert await db.scalar(select(SafetyEvent).where(SafetyEvent.user_id == user.id)) is None


async def _no_training(db: AsyncSession, user_id: int) -> list[HealthConstraint]:
    return list(
        await db.scalars(
            select(HealthConstraint).where(
                HealthConstraint.user_id == user_id,
                HealthConstraint.kind == ConstraintKind.NO_TRAINING,
            )
        )
    )


async def test_llm_red_flag_missed_by_regex_adds_no_training(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    doc = await _document(db, user, "echo.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, {**CLEAN, "red_flags": ["Severe aortic stenosis", "  "]})
    text = b"Echocardiography: severe aortic stenosis, valve area 0.8 cm2."
    assert safety.match_red_flags(text.decode()) == ()  # the regex misses it

    outcome = await service.process_document(db, user, doc.id, text)

    [row] = await _no_training(db, user.id)
    assert row.active
    assert row.source == "document"
    assert row.document_id == doc.id
    assert "Severe aortic stenosis" in (row.description_enc or "")
    assert row in outcome.constraints
    assert "Severe aortic stenosis" in outcome.message.text
    assert "doctor" in outcome.message.text
    assert outcome.message.status is service.Status.SAFETY
    assert user.training_hold is False
    [event] = await db.scalars(select(SafetyEvent).where(SafetyEvent.user_id == user.id))
    assert event.source == "document"
    assert event.matched == [service.LLM_DOC_RED_FLAG]  # rule id only, never the finding


async def test_llm_red_flag_message_is_in_the_users_language(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db, lang=Language.RU)
    doc = await _document(db, user, "echo.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, {**CLEAN, "red_flags": ["Выраженный аортальный стеноз"]})
    outcome = await service.process_document(db, user, doc.id, b"Echo: aortic stenosis")
    assert "Выраженный аортальный стеноз" in outcome.message.text
    assert "врач" in outcome.message.text


async def test_regex_and_llm_red_flags_add_one_constraint_and_one_event(
    db: AsyncSession, fake_llm: FakeLLM
) -> None:
    user = await make_user(db)
    doc = await _document(db, user, "ecg.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, {**CLEAN, "red_flags": ["Chest pain on exertion"]})

    outcome = await service.process_document(db, user, doc.id, b"Chest pain on exertion.")

    assert len(await _no_training(db, user.id)) == 1
    assert outcome.red_flags == ("chest_pain",)
    events = list(await db.scalars(select(SafetyEvent).where(SafetyEvent.user_id == user.id)))
    assert len(events) == 1


async def test_no_red_flags_from_either_adds_nothing(db: AsyncSession, fake_llm: FakeLLM) -> None:
    user = await make_user(db)
    doc = await _document(db, user, "ok.txt", "text/plain")
    fake_llm.respond(Purpose.DOC_EXTRACT, {**CLEAN, "red_flags": []})
    outcome = await service.process_document(db, user, doc.id, b"Normal ECG.")
    assert await _no_training(db, user.id) == []
    assert outcome.message.status is service.Status.OK
    assert await db.scalar(select(SafetyEvent).where(SafetyEvent.user_id == user.id)) is None
