"""Deterministic profile answer parsing (no LLM)."""

from __future__ import annotations

from typing import Any

import pytest

from app.domain import profile
from app.domain.profile import BY_KEY, InvalidAnswer, parse_answer, parse_days, parse_volume


@pytest.mark.parametrize(
    ("text", "days"),
    [
        ("mon, wed, sat", ["mon", "wed", "sat"]),
        ("Monday and Friday", ["mon", "fri"]),
        ("пн ср пт", ["mon", "wed", "fri"]),
        ("вторник, четверг и субботу", ["tue", "thu", "sat"]),
        ("weekdays", ["mon", "tue", "wed", "thu", "fri"]),
        ("выходные", ["sat", "sun"]),
        ("1 3 7", ["mon", "wed", "sun"]),
        ("sun, mon", ["mon", "sun"]),
    ],
)
def test_days(text: str, days: list[str]) -> None:
    assert parse_days(text) == days


@pytest.mark.parametrize("text", ["sometimes", "", "every 2nd day"])
def test_days_invalid(text: str) -> None:
    with pytest.raises(InvalidAnswer):
        parse_days(text)


@pytest.mark.parametrize(
    ("text", "volume"),
    [
        ("5 h, 30 km", {"hours": 5.0, "km": 30.0}),
        ("4", {"hours": 4.0, "km": None}),
        ("40 км", {"hours": None, "km": 40.0}),
        ("3,5 ч", {"hours": 3.5, "km": None}),
        ("90 min", {"hours": 1.5, "km": None}),
    ],
)
def test_volume(text: str, volume: dict[str, Any]) -> None:
    assert parse_volume(text) == volume


@pytest.mark.parametrize(
    ("key", "text", "lang", "value"),
    [
        ("age", "I'm 34", "en", 34),
        ("height_cm", "1,78", "ru", 178.0),
        ("weight_kg", "72,5 кг", "ru", 72.5),
        ("sex", "женский", "ru", "female"),
        ("experience", "1–3 years", "en", "intermediate"),
        ("location", "gym", "en", "gym"),
        ("sports", "бег, вело, йога", "ru", ["running", "cycling", "йога"]),
        ("equipment", "dumbbells and a pull-up bar", "en", ["dumbbells", "pullup_bar"]),
        ("availability_minutes", "1.5 h", "en", 90),
        ("availability_minutes", "45", "en", 45),
        ("injuries", "  knee  ", "en", "knee"),
    ],
)
def test_parse_answer(key: str, text: str, lang: str, value: Any) -> None:
    assert parse_answer(BY_KEY[key], text, lang) == value


@pytest.mark.parametrize(
    ("key", "text"),
    [("age", "abc"), ("age", "7"), ("height_cm", "400"), ("sex", "maybe"), ("injuries", " ")],
)
def test_parse_answer_invalid(key: str, text: str) -> None:
    with pytest.raises(InvalidAnswer):
        parse_answer(BY_KEY[key], text, "en")


def test_callback_data_fits_telegram_limit() -> None:
    for q in profile.QUESTIONS:
        for option in q.options or ("x",):
            assert len(f"q:t:{q.key}:{option}".encode()) <= 64
        assert len(f"pe:{q.key}".encode()) <= 64


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("none", "none"),
        ("None.", "none"),
        ("  Nope! ", "none"),
        ("Нет", "none"),
        ("ничего", "none"),
        ("skip", "declined"),
        ("Пропустить", "declined"),
        ("rather not", "declined"),
        ("no injuries but my knee was sore last year", None),
        ("what about sleep?", None),
        ("", None),
    ],
)
def test_health_reply_kind(text: str, kind: str | None) -> None:
    assert profile.health_reply_kind(text) == kind


def test_health_status() -> None:
    from app.db.models import Profile

    row = Profile(user_id=1, data={}, meta={})
    assert profile.health_status(row) == "unknown"
    row.data = {"skipped": ["injuries"]}
    assert profile.health_status(row) == "declined"
    row.health_enc = {"injuries": "none"}
    assert profile.health_status(row) == "none"
    row.health_enc = {"medications": "beta blockers"}
    assert profile.health_status(row) == "known"
    assert profile.health_status(None) == "unknown"


def test_meta_asked_topics_are_normalized_and_bounded() -> None:
    from app.db.models import Profile

    row = Profile(user_id=1, data={}, meta={})
    profile.mark_asked(row, profile.TOPIC_HEALTH)
    profile.mark_asked(row, "Weekly Volume!")
    profile.mark_asked(row, "weekly_volume")
    assert list(profile.asked(row)) == ["health", "weekly_volume"]
    for n in range(profile.ASKED_MAX + 5):
        profile.mark_asked(row, f"t{n}")
    assert len(profile.asked(row)) == profile.ASKED_MAX
    assert profile.was_asked(row, profile.TOPIC_HEALTH)  # core topics are never evicted
    profile.set_pending(row, profile.PENDING_PLAN)
    assert profile.pending(row) == "plan"
    profile.set_pending(row, None)
    assert profile.pending(row) is None
