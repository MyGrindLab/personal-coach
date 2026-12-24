from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from app.domain.readiness import compute

DAY = dt.date(2026, 12, 3)


@dataclass
class Day:
    date: dt.date
    sleep_s: int | None = None
    sleep_score: int | None = None
    hrv_avg: float | None = None
    bb_max: int | None = None
    resting_hr: int | None = None


def history(hrv: float = 60, rhr: int = 50) -> list[Day]:
    return [Day(DAY - dt.timedelta(days=i), hrv_avg=hrv, resting_hr=rhr) for i in range(1, 8)]


def test_no_data_is_unknown() -> None:
    result = compute(DAY, None, [], None)
    assert result.score is None
    assert result.label == "unknown"


def test_good_day_is_high() -> None:
    today = Day(DAY, sleep_s=8 * 3600, sleep_score=85, hrv_avg=66, bb_max=90, resting_hr=48)
    result = compute(DAY, today, history(), {"fatigue": 2, "mood": 8})
    assert result.label == "high"
    assert result.score is not None
    assert result.score >= 70
    effects = {f.name: f.effect for f in result.factors}
    assert effects["hrv"] == "positive"
    assert effects["sleep_h"] == "positive"


def test_bad_day_is_low() -> None:
    today = Day(DAY, sleep_s=5 * 3600, sleep_score=40, hrv_avg=45, bb_max=25, resting_hr=57)
    result = compute(DAY, today, history(), {"fatigue": 9, "soreness": 8})
    assert result.label == "low"
    assert {f.name for f in result.factors if f.effect == "negative"} >= {"hrv", "resting_hr"}


def test_hrv_needs_three_baseline_days() -> None:
    today = Day(DAY, hrv_avg=40)
    result = compute(DAY, today, history()[:2], None)
    assert result.label == "unknown"


def test_pain_caps_the_score() -> None:
    today = Day(DAY, sleep_s=9 * 3600, bb_max=100)
    result = compute(DAY, today, [], {"pain_locations": ["knee"]})
    assert result.score == 40
    assert result.label == "low"
    assert any(f.name == "pain" and f.value == "knee" for f in result.factors)


def test_checkin_only() -> None:
    result = compute(DAY, None, [], {"fatigue": 1, "soreness": 1, "mood": 10, "sleep_quality": 10})
    assert result.score == 100
