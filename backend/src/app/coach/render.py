"""Deterministic, localized rendering of coach objects into Telegram text + buttons."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any

from app.coach.schemas import ExerciseExplanation
from app.domain.goals import GoalAssessment, GoalTarget
from app.domain.plans.schema import Exercise, Plan, Session
from app.domain.readiness import Readiness
from app.i18n import t
from app.notify.base import Button, Keyboard

EXERCISE_CALLBACK_PREFIX = "ex:"
HOLD_CLEAR_CALLBACK = "hold:clear"
MAX_EXERCISE_BUTTONS = 8


def _intensity(session: Session, lang: str) -> str:
    parts: list[str] = []
    if session.intensity.hr_zone is not None:
        parts.append(t("coaching.render.zone", lang, zone=session.intensity.hr_zone))
    pace = session.intensity.pace_min_km
    if pace is not None:
        parts.append(t("coaching.render.pace", lang, low=_pace(pace.from_), high=_pace(pace.to)))
    if session.intensity.rpe is not None:
        parts.append(t("coaching.render.rpe", lang, rpe=session.intensity.rpe))
    return ", ".join(parts)


def _pace(minutes: float) -> str:
    whole = int(minutes)
    seconds = round((minutes - whole) * 60)
    if seconds == 60:
        whole, seconds = whole + 1, 0
    return f"{whole}:{seconds:02d}"


def _exercise_line(exercise: Exercise, lang: str) -> str:
    dose: list[str] = []
    if exercise.sets and exercise.reps:
        dose.append(f"{exercise.sets}×{exercise.reps}")
    elif exercise.reps:
        dose.append(f"×{exercise.reps}")
    if exercise.duration_s:
        dose.append(t("coaching.render.seconds", lang, s=exercise.duration_s))
    if exercise.rest_s:
        dose.append(t("coaching.render.rest", lang, s=exercise.rest_s))
    if exercise.load_hint:
        dose.append(exercise.load_hint)
    return f"  • {exercise.name}" + (f" — {', '.join(dose)}" if dose else "")


def session_text(session: Session, lang: str, *, with_date: bool = False) -> str:
    """Multi-line description of one session (what, how long, intensity, blocks, why)."""
    if session.type == "rest":
        head = t("coaching.render.rest_day", lang)
        lines = [f"{session.date.isoformat()} — {head}" if with_date else head]
        if session.why:
            lines.append(session.why)
        return "\n".join(lines)
    title = f"{session.title} — {t('coaching.render.minutes', lang, n=session.duration_min)}"
    intensity = _intensity(session, lang)
    if intensity:
        title += f", {intensity}"
    lines = [f"{session.date.isoformat()}: {title}" if with_date else title]
    for block in session.blocks:
        label = t(f"coaching.render.block.{block.kind}", lang)
        repeats = f" ×{block.repeats}" if block.repeats else ""
        lines.append(f"{label}{repeats}: {block.description}".rstrip(": "))
        lines.extend(_exercise_line(e, lang) for e in block.exercises)
    if session.why:
        lines.append(t("coaching.render.why", lang, why=session.why))
    return "\n".join(lines)


def session_short(session: Session, lang: str) -> str:
    if session.type == "rest":
        return f"{session.date.strftime('%d.%m')} — {t('coaching.render.rest_day', lang)}"
    intensity = _intensity(session, lang)
    minutes = t("coaching.render.minutes", lang, n=session.duration_min)
    return f"{session.date.strftime('%d.%m')} — {session.title}, {minutes}" + (
        f", {intensity}" if intensity else ""
    )


def exercise_buttons(sessions: Sequence[Session], lang: str) -> Keyboard | None:
    """One "How to: <name>" button per distinct exercise (callback `ex:<exercise_key>`)."""
    seen: dict[str, str] = {}
    for session in sessions:
        for exercise in session.exercises():
            seen.setdefault(exercise.exercise_key, exercise.name)
    rows = [
        [
            Button(
                t("coaching.render.how_to", lang, name=name[:40]),
                callback_data=f"{EXERCISE_CALLBACK_PREFIX}{key}",
            )
        ]
        for key, name in list(seen.items())[:MAX_EXERCISE_BUTTONS]
    ]
    return rows or None


def hold_buttons(lang: str) -> Keyboard:
    return [[Button(t("coach.hold_clear_button", lang), callback_data=HOLD_CLEAR_CALLBACK)]]


def explanation_text(name: str, content: ExerciseExplanation, lang: str) -> str:
    lines = [
        name,
        t("coaching.explain.how_to", lang),
        content.how_to,
        t("coaching.explain.sets_reps", lang, value=content.sets_reps),
    ]
    if content.cues:
        lines.append(t("coaching.explain.cues", lang))
        lines.extend(f"• {cue}" for cue in content.cues)
    if content.mistakes:
        lines.append(t("coaching.explain.mistakes", lang))
        lines.extend(f"• {m}" for m in content.mistakes)
    lines.append(t("coaching.explain.easier", lang, value=content.easier))
    lines.append(t("coaching.explain.harder", lang, value=content.harder))
    return "\n".join(lines)


def target_text(target: GoalTarget | dict[str, Any] | None, lang: str) -> str:
    if target is None:
        return "-"
    data = target if isinstance(target, dict) else target.model_dump(mode="json")
    parts: list[str] = []
    if data.get("distance_km"):
        parts.append(t("coaching.render.km", lang, km=data["distance_km"]))
    if data.get("target_time_s"):
        seconds = int(data["target_time_s"])
        parts.append(f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}")
    if data.get("event_date"):
        parts.append(str(data["event_date"]))
    if data.get("metric"):
        parts.append(str(data["metric"]))
    return ", ".join(parts) or "-"


def assessment_text(assessment: GoalAssessment, lang: str) -> str:
    lines = [t("coaching.goal.parsed", lang, target=target_text(assessment.target, lang))]
    if assessment.realistic:
        lines.append(t("coaching.goal.realistic", lang, reason=assessment.reason))
    else:
        lines.append(t("coaching.goal.unrealistic", lang, reason=assessment.reason))
        if assessment.adjusted_target is not None or assessment.adjusted_description:
            proposal = assessment.adjusted_description or target_text(
                assessment.adjusted_target, lang
            )
            lines.append(t("coaching.goal.proposal", lang, proposal=proposal))
    return "\n".join(lines)


def plan_text(plan: Plan, lang: str, *, today: dt.date | None = None) -> str:
    """Plan summary + phases + first detailed week."""
    lines = [plan.title, plan.rationale]
    if plan.phases:
        lines.append(t("coaching.render.phases", lang))
        lines.extend(f"• {p.name} ({p.weeks}): {p.focus}" for p in plan.phases)
    if plan.weeks:
        first = plan.weeks[0]
        lines.append(t("coaching.render.first_week", lang, focus=first.focus))
        lines.extend(session_short(s, lang) for s in first.sessions)
    return "\n".join(line for line in lines if line)


def readiness_text(readiness: Readiness, lang: str) -> str:
    if readiness.score is None:
        return t("coaching.readiness.unknown", lang)
    label = t(f"coaching.readiness.label.{readiness.label}", lang)
    factors = [
        t(f"coaching.readiness.factor.{f.name}", lang, value=f.value)
        for f in readiness.factors
        if f.value is not None
    ]
    head = t("coaching.readiness.score", lang, score=readiness.score, label=label)
    return head + (f" ({'; '.join(factors)})" if factors else "")
