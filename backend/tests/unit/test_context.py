"""Context assembly (design 5.4): constraints always present; truncation order holds."""

from __future__ import annotations

import datetime as dt

from app.coach import context as ctx
from app.coach.context import ContextData, assemble, estimate_tokens
from app.coach.prompts import HOLD_RULE, system_prompt
from app.llm.base import Msg

TODAY = dt.date(2026, 12, 3)


def full_data(*, history: int = 20, filler: int = 200) -> ContextData:
    pad = "x" * filler
    return ContextData(
        lang="ru",
        today=TODAY,
        hold=False,
        constraints=["max HR zone 2 — после операции", "no impact (no running) — колено"],
        health_notes=["injuries: ACL 2024"],
        profile=[f"profile {i} {pad}" for i in range(5)],
        goal=[f"goal {i} {pad}" for i in range(3)],
        readiness=[f"readiness {i} {pad}" for i in range(3)],
        plan=[f"plan {i} {pad}" for i in range(7)],
        metrics=[f"metric {i} {pad}" for i in range(14)],
        activities=[f"activity {i} {pad}" for i in range(10)],
        checkins=[f"checkin {i} {pad}" for i in range(7)],
        documents=[f"document {i} {pad}" for i in range(3)],
        history=[Msg("user" if i % 2 else "assistant", f"msg {i} {pad}") for i in range(history)],
    )


def test_everything_fits_in_a_large_budget() -> None:
    bundle = assemble(full_data(), budget_tokens=100_000)
    assert len(bundle.history) == 20
    assert bundle.dropped_history == 0
    text = bundle.text()
    for title in (ctx.TITLE_CONSTRAINTS, ctx.TITLE_PROFILE, ctx.TITLE_DOCUMENTS):
        assert title in text


def test_history_is_trimmed_first_oldest_first() -> None:
    data = full_data()
    full = assemble(data, budget_tokens=100_000).tokens()
    # Budget that requires dropping exactly a few history messages.
    per_message = estimate_tokens(data.history[0].content)
    bundle = assemble(full_data(), budget_tokens=full - 3 * per_message)
    assert 0 < bundle.dropped_history <= 4
    assert bundle.history[-1].content.startswith("msg 19")  # newest kept
    assert not any(m.content.startswith("msg 0 ") for m in bundle.history)
    # No context block was touched while history could still be trimmed.
    assert len(bundle.block(ctx.TITLE_DOCUMENTS).lines) == 3  # type: ignore[union-attr]


def test_blocks_are_trimmed_from_the_bottom_after_history() -> None:
    data = full_data()
    no_history = assemble(full_data(history=0), budget_tokens=100_000).tokens()
    bundle = assemble(data, budget_tokens=no_history - 100)
    assert bundle.history == []
    documents = bundle.block(ctx.TITLE_DOCUMENTS)
    profile = bundle.block(ctx.TITLE_PROFILE)
    assert documents is not None
    assert profile is not None
    assert len(documents.lines) < 3
    assert len(profile.lines) == 5  # higher priority untouched
    assert bundle.tokens() <= no_history - 100


def test_constraints_survive_any_budget() -> None:
    bundle = assemble(full_data(), budget_tokens=1)
    text = bundle.text()
    assert "max HR zone 2 — после операции" in text
    assert "no impact (no running) — колено" in text
    assert "injuries: ACL 2024" in text
    assert "training_hold: no" in text
    # All lower-priority blocks dropped.
    for title in (ctx.TITLE_PROFILE, ctx.TITLE_METRICS, ctx.TITLE_DOCUMENTS):
        assert title not in text
    assert bundle.history == []


def test_truncation_order_matches_priority() -> None:
    """Shrinking the budget step by step empties blocks strictly bottom-up."""
    order = [
        ctx.TITLE_DOCUMENTS,
        ctx.TITLE_CHECKINS,
        ctx.TITLE_ACTIVITIES,
        ctx.TITLE_METRICS,
        ctx.TITLE_PLAN,
        ctx.TITLE_READINESS,
        ctx.TITLE_GOAL,
        ctx.TITLE_PROFILE,
    ]
    emptied: list[str] = []
    for budget in range(4000, 0, -50):
        bundle = assemble(full_data(), budget_tokens=budget)
        for title in order:
            block = bundle.block(title)
            assert block is not None
            if not block.lines and title not in emptied:
                emptied.append(title)
    assert emptied == order


def test_no_constraints_and_hold_flag_rendered() -> None:
    data = ContextData(lang="en", today=TODAY, hold=True)
    text = assemble(data).text()
    assert "none recorded" in text
    assert "training_hold: YES" in text


def test_messages_layout() -> None:
    bundle = assemble(full_data(history=2), budget_tokens=100_000)
    messages = bundle.messages("SYS", "TASK", "question?")
    assert messages[0].role == "system"
    assert messages[0].content.startswith("SYS")
    assert "# Task\nTASK" in messages[0].content
    assert [m.role for m in messages[1:3]] == ["assistant", "user"]
    assert messages[-1] == Msg("user", "question?")
    assert bundle.messages("SYS", "TASK")[-1] == Msg("user", "TASK")


def test_system_prompt_tone_language_and_hold() -> None:
    ru = system_prompt("ru", hold=False)
    assert "Russian" in ru
    assert "NOT a doctor" in ru
    assert "No filler" in ru
    assert "one short" in ru
    assert HOLD_RULE not in ru
    assert HOLD_RULE in system_prompt("en", hold=True)
    assert "English" in system_prompt("en", hold=False)
