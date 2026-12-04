"""Deterministic readiness score (design 5.4 item 4, `GET /readiness/today`).

Components (each 0-100, weighted, averaged over the ones with data):
    hrv      0.30  today's HRV vs the mean of the previous 7 days (needs >= 3 values)
    sleep    0.25  hours (4 h → 0, 8 h → 100), averaged with the sleep score if present
    bb       0.20  Body Battery max
    rhr      0.10  resting HR vs the previous-7-day mean (each +1 bpm costs 8 points)
    checkin  0.15  fatigue/soreness (high = bad), mood/sleep_quality (high = good)
Reported pain in today's check-in caps the score at 40.
Label: >= 70 high, >= 45 moderate, else low; no data → score null, label `unknown`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from statistics import mean
from typing import Any, Literal, Protocol

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Checkin, DailyMetric

Label = Literal["high", "moderate", "low", "unknown"]
Effect = Literal["positive", "negative", "neutral"]

WEIGHTS: Mapping[str, float] = {
    "hrv": 0.30,
    "sleep": 0.25,
    "bb": 0.20,
    "rhr": 0.10,
    "checkin": 0.15,
}
BASELINE_DAYS = 7
PAIN_CAP = 40


class ReadinessFactor(BaseModel):
    name: str
    value: float | str | None
    baseline: float | str | None
    effect: Effect


class Readiness(BaseModel):
    date: dt.date
    score: int | None
    label: Label
    factors: list[ReadinessFactor]


class MetricsDay(Protocol):
    @property
    def date(self) -> dt.date: ...
    @property
    def sleep_s(self) -> int | None: ...
    @property
    def sleep_score(self) -> int | None: ...
    @property
    def hrv_avg(self) -> float | None: ...
    @property
    def bb_max(self) -> int | None: ...
    @property
    def resting_hr(self) -> int | None: ...


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))


def _label(score: int | None) -> Label:
    if score is None:
        return "unknown"
    if score >= 70:
        return "high"
    if score >= 45:
        return "moderate"
    return "low"


def _scale_1_10(value: Any, *, high_is_good: bool) -> float | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    clamped = max(1.0, min(10.0, float(value)))
    good = (clamped - 1) / 9 * 100
    return good if high_is_good else 100 - good


def compute(
    day: dt.date,
    today: MetricsDay | None,
    history: Sequence[MetricsDay],
    checkin: Mapping[str, Any] | None,
) -> Readiness:
    """Pure function; `history` = previous days (any order), `checkin` = parsed check-in."""
    components: dict[str, float] = {}
    factors: list[ReadinessFactor] = []

    if today is not None and today.hrv_avg is not None:
        past = [m.hrv_avg for m in history if m.hrv_avg is not None]
        if len(past) >= 3:
            baseline = mean(past)
            ratio = today.hrv_avg / baseline if baseline else 1.0
            components["hrv"] = _clamp(70 + (ratio - 1) * 200)
            effect: Effect = (
                "positive" if ratio >= 1.03 else "negative" if ratio <= 0.92 else "neutral"
            )
            factors.append(
                ReadinessFactor(
                    name="hrv",
                    value=round(today.hrv_avg, 1),
                    baseline=round(baseline, 1),
                    effect=effect,
                )
            )

    if today is not None and (today.sleep_s is not None or today.sleep_score is not None):
        parts: list[float] = []
        hours = today.sleep_s / 3600 if today.sleep_s is not None else None
        if hours is not None:
            parts.append(_clamp((hours - 4) / 4 * 100))
        if today.sleep_score is not None:
            parts.append(_clamp(float(today.sleep_score)))
        components["sleep"] = mean(parts)
        if hours is not None:
            effect = "positive" if hours >= 7 else "negative" if hours < 6 else "neutral"
            factors.append(
                ReadinessFactor(name="sleep_h", value=round(hours, 1), baseline=None, effect=effect)
            )
        if today.sleep_score is not None:
            score = today.sleep_score
            effect = "positive" if score >= 75 else "negative" if score < 60 else "neutral"
            factors.append(
                ReadinessFactor(name="sleep_score", value=score, baseline=None, effect=effect)
            )

    if today is not None and today.bb_max is not None:
        components["bb"] = _clamp(float(today.bb_max))
        effect = (
            "positive" if today.bb_max >= 70 else "negative" if today.bb_max < 40 else "neutral"
        )
        factors.append(
            ReadinessFactor(name="body_battery", value=today.bb_max, baseline=None, effect=effect)
        )

    if today is not None and today.resting_hr is not None:
        past_rhr = [m.resting_hr for m in history if m.resting_hr is not None]
        if len(past_rhr) >= 3:
            baseline = mean(past_rhr)
            diff = today.resting_hr - baseline
            components["rhr"] = _clamp(75 - diff * 8)
            effect = "positive" if diff <= -2 else "negative" if diff >= 4 else "neutral"
            factors.append(
                ReadinessFactor(
                    name="resting_hr",
                    value=today.resting_hr,
                    baseline=round(baseline, 1),
                    effect=effect,
                )
            )

    pain = False
    if checkin:
        parts = [
            v
            for v in (
                _scale_1_10(checkin.get("fatigue"), high_is_good=False),
                _scale_1_10(checkin.get("soreness"), high_is_good=False),
                _scale_1_10(checkin.get("mood"), high_is_good=True),
                _scale_1_10(checkin.get("sleep_quality"), high_is_good=True),
            )
            if v is not None
        ]
        if parts:
            components["checkin"] = mean(parts)
            value = round(components["checkin"])
            effect = "positive" if value >= 65 else "negative" if value < 40 else "neutral"
            factors.append(
                ReadinessFactor(name="checkin", value=value, baseline=None, effect=effect)
            )
        locations = checkin.get("pain_locations")
        if isinstance(locations, list) and locations:
            pain = True
            factors.append(
                ReadinessFactor(
                    name="pain",
                    value=", ".join(map(str, locations)),
                    baseline=None,
                    effect="negative",
                )
            )

    if not components:
        return Readiness(date=day, score=None, label="unknown", factors=factors)
    total_weight = sum(WEIGHTS[name] for name in components)
    score = round(sum(WEIGHTS[name] * value for name, value in components.items()) / total_weight)
    if pain:
        score = min(score, PAIN_CAP)
    return Readiness(date=day, score=score, label=_label(score), factors=factors)


async def readiness_for(session: AsyncSession, user_id: int, day: dt.date) -> Readiness:
    """Load today's metrics, the previous 7 days, and the day's latest check-in, then compute."""
    rows = list(
        await session.scalars(
            select(DailyMetric).where(
                DailyMetric.user_id == user_id,
                DailyMetric.date.between(day - dt.timedelta(days=BASELINE_DAYS), day),
            )
        )
    )
    today = next((r for r in rows if r.date == day), None)
    history = [r for r in rows if r.date != day]
    checkin = await session.scalar(
        select(Checkin)
        .where(Checkin.user_id == user_id, Checkin.local_date == day)
        .order_by(Checkin.created_at.desc(), Checkin.id.desc())
        .limit(1)
    )
    return compute(day, today, history, checkin.parsed if checkin else None)
