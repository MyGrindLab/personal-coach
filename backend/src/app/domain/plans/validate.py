"""Deterministic hard filter for generated/adjusted sessions (design 5.6). MUST run on every one.

`check_session` lists violations of the active `Rules`. The coach re-asks the LLM once with
`violations_prompt(...)`; whatever still violates is replaced by `safe_replacement(...)`
(rest, or a gentle mobility session), with `why` naming the constraint.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.health.constraints import Rules
from app.domain.plans.schema import Exercise, Intensity, Plan, PlanWeek, Session, SessionBlock
from app.i18n import t

_IMPACT_SPORT_STEMS = ("run", "jog", "jump", "plyo", "sprint", "бег", "прыж")


@dataclass(frozen=True, slots=True)
class Violation:
    code: str  # zone | rpe | duration | tag | exercise | impact_sport | no_training | hold | day
    value: str
    limit: str

    def for_llm(self) -> str:
        return f"{self.code}: {self.value} (limit: {self.limit})"

    def localized(self, lang: str) -> str:
        return t(f"coaching.violation.{self.code}", lang, value=self.value, limit=self.limit)


def _is_impact_sport(sport: str) -> bool:
    lowered = sport.lower()
    return any(stem in lowered for stem in _IMPACT_SPORT_STEMS)


def check_session(session: Session, rules: Rules) -> list[Violation]:
    if session.type == "rest":
        return []
    out: list[Violation] = []
    if rules.hold:
        out.append(Violation("hold", session.type, "training hold"))
    if rules.no_training:
        out.append(Violation("no_training", session.type, "no training"))
    if rules.available_days is not None and session.date.weekday() not in rules.available_days:
        out.append(Violation("day", session.date.strftime("%a"), "available days"))
    max_zone = rules.effective_max_zone
    zone = session.intensity.hr_zone
    if max_zone is not None:
        if zone is not None and zone > max_zone:
            out.append(Violation("zone", str(zone), str(max_zone)))
        elif zone is None and session.type in ("interval", "tempo"):
            # Hard session types without an explicit zone can't be shown to respect the cap.
            out.append(Violation("zone", session.type, str(max_zone)))
    rpe = session.intensity.rpe
    if rules.max_rpe is not None and rpe is not None and rpe > rules.max_rpe:
        out.append(Violation("rpe", str(rpe), str(rules.max_rpe)))
    if rules.max_minutes is not None and session.duration_min > rules.max_minutes:
        out.append(Violation("duration", str(session.duration_min), str(rules.max_minutes)))
    if rules.no_impact and _is_impact_sport(session.sport):
        out.append(Violation("impact_sport", session.sport, "no impact"))
    for exercise in session.exercises():
        banned = sorted(rules.avoid_tags.intersection(exercise.tags))
        if banned:
            out.append(Violation("tag", exercise.exercise_key, ",".join(banned)))
        if exercise.exercise_key in rules.avoid_exercises:
            out.append(Violation("exercise", exercise.exercise_key, "avoid"))
    return out


def check_sessions(sessions: Sequence[Session], rules: Rules) -> dict[int, list[Violation]]:
    """Violations keyed by the session's position in `sessions` (only violating ones)."""
    result: dict[int, list[Violation]] = {}
    for index, session in enumerate(sessions):
        violations = check_session(session, rules)
        if violations:
            result[index] = violations
    return result


def violations_prompt(sessions: Sequence[Session], found: dict[int, list[Violation]]) -> str:
    """The single re-ask message listing every violation (English, for the model)."""
    lines = [
        "These sessions violate the user's HARD constraints. Fix them and return the complete "
        "corrected output in the same format. Do not break any other constraint."
    ]
    for index, violations in found.items():
        session = sessions[index]
        details = "; ".join(v.for_llm() for v in violations)
        lines.append(f"- {session.date.isoformat()} '{session.title}': {details}")
    return "\n".join(lines)


def safe_replacement(
    session: Session, violations: Sequence[Violation], rules: Rules, lang: str
) -> Session:
    """Rest when training is blocked or the day is unavailable; otherwise 20 min mobility."""
    reasons = "; ".join(dict.fromkeys(v.localized(lang) for v in violations))
    why = t("coaching.replaced_why", lang, reasons=reasons)
    day_blocked = any(v.code == "day" for v in violations)
    if rules.training_blocked or day_blocked:
        return Session(
            date=session.date,
            sport="rest",
            type="rest",
            title=t("coaching.rest_title", lang),
            duration_min=0,
            intensity=Intensity(hr_zone=None, pace_min_km=None, rpe=None),
            blocks=[],
            why=why,
        )
    minutes = 20 if rules.max_minutes is None else max(5, min(20, rules.max_minutes))
    rpe = 2 if rules.max_rpe is None else max(1, min(2, rules.max_rpe))
    mobility = [
        Exercise(
            exercise_key=key,
            name=t(f"coaching.mobility.{key}", lang),
            sets=None,
            reps=None,
            duration_s=seconds,
            rest_s=None,
            load_hint=None,
            tags=[],
        )
        for key, seconds in (
            ("cat_cow", 120),
            ("hip_flexor_stretch", 120),
            ("thoracic_rotation", 120),
        )
        if key not in rules.avoid_exercises
    ]
    return Session(
        date=session.date,
        sport="mobility",
        type="mobility",
        title=t("coaching.mobility_title", lang),
        duration_min=minutes,
        intensity=Intensity(hr_zone=1, pace_min_km=None, rpe=rpe),
        blocks=[
            SessionBlock(
                kind="main",
                description=t("coaching.mobility_description", lang),
                repeats=None,
                exercises=mobility,
            )
        ],
        why=why,
    )


def enforce_sessions(
    sessions: Sequence[Session], rules: Rules, lang: str
) -> tuple[list[Session], int]:
    """Replace every violating session. Returns (sessions, number replaced)."""
    out: list[Session] = []
    replaced = 0
    for session in sessions:
        violations = check_session(session, rules)
        if violations:
            out.append(safe_replacement(session, violations, rules, lang))
            replaced += 1
        else:
            out.append(session)
    return out, replaced


def enforce_plan(plan: Plan, rules: Rules, lang: str) -> tuple[Plan, int]:
    weeks: list[PlanWeek] = []
    total = 0
    for week in plan.weeks:
        sessions, replaced = enforce_sessions(week.sessions, rules, lang)
        total += replaced
        weeks.append(week.model_copy(update={"sessions": sessions}))
    return plan.model_copy(update={"weeks": weeks}), total
