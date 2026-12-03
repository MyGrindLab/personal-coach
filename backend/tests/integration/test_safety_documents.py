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
from app.db.models import ConstraintKind, SafetyEvent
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
