"""APP_ENV=e2e canned LLM responses (the `FakeLLM.fallback` built by `llm.factory`).

E2E runs never reach OpenAI, but the bot and worker flows (chat, plan, morning, review,
weekly, documents) still need well-formed answers. Responses depend only on the requested
schema and the dates in the task, so they are deterministic and always pass the plan
validator's shape checks: easy, short, zone-2 sessions with no tagged exercises.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ValidationError

from app.coach.schemas import (
    ChatIntent,
    ChatReply,
    CheckinExtract,
    ConstraintProposals,
    DocExtract,
    ExerciseExplanation,
    GoalAssessment,
    Plan,
    PlanWeek,
    ProfileUpdates,
    Session,
)
from app.domain.plans.schema import Phase
from app.llm.base import Msg, Purpose

TEXT: dict[Purpose, str] = {
    Purpose.MORNING: "Good morning! Readiness looks fine. Today's session is below; keep it easy.",
    Purpose.REVIEW: "Nice work. The session was within the planned effort; recover well.",
    Purpose.WEEKLY: "Solid week. Keep the easy days easy and sleep well.",
    Purpose.CHAT_REPLY: "Got it.",
    Purpose.DOC_EXTRACT: "Medical document (e2e). No findings.",
}
DEFAULT_TEXT = "OK (e2e)."

_RANGE = re.compile(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})")
_PLANNED = re.compile(r"Planned session JSON: (\{.*\})")


def _text_of(messages: Sequence[Msg]) -> str:
    """The task part of the prompt (after `# Task`), else everything."""
    text = "\n".join(m.content for m in messages)
    _, sep, task = text.partition("# Task")
    return task if sep else text


def _window(messages: Sequence[Msg]) -> tuple[dt.date, dt.date]:
    """The `start..end` range from the task (falls back to tomorrow + 13 days)."""
    match = _RANGE.search(_text_of(messages))
    if match is not None:
        return dt.date.fromisoformat(match.group(1)), dt.date.fromisoformat(match.group(2))
    start = dt.datetime.now(dt.UTC).date() + dt.timedelta(days=1)
    return start, start + dt.timedelta(days=13)


def _session(day: dt.date) -> Session:
    if day.weekday() not in (1, 3, 5):  # Tue/Thu/Sat
        return Session.model_validate(
            {
                "date": day,
                "sport": "rest",
                "type": "rest",
                "title": "Rest",
                "duration_min": 0,
                "intensity": {"hr_zone": None, "pace_min_km": None, "rpe": None},
                "blocks": [],
                "why": "Recovery.",
            }
        )
    return Session.model_validate(
        {
            "date": day,
            "sport": "running",
            "type": "easy",
            "title": "Easy run",
            "duration_min": 30,
            "intensity": {"hr_zone": 2, "pace_min_km": None, "rpe": 3},
            "blocks": [
                {
                    "kind": "main",
                    "description": "Easy continuous run",
                    "repeats": None,
                    "exercises": [
                        {
                            "exercise_key": "easy_run",
                            "name": "Easy run",
                            "sets": None,
                            "reps": None,
                            "duration_s": 1800,
                            "rest_s": None,
                            "load_hint": None,
                            "tags": [],
                        }
                    ],
                }
            ],
            "why": "Build the aerobic base.",
        }
    )


def _sessions(start: dt.date, end: dt.date) -> list[Session]:
    days = (end - start).days + 1
    return [_session(start + dt.timedelta(days=i)) for i in range(max(days, 0))]


def _plan(messages: Sequence[Msg]) -> Plan:
    start, end = _window(messages)
    weeks = []
    week_start = start
    index = 1
    while week_start <= end:
        week_end = min(week_start + dt.timedelta(days=6), end)
        weeks.append(
            PlanWeek(
                index=index,
                start_date=week_start,
                focus="Base",
                sessions=_sessions(week_start, week_end),
            )
        )
        week_start += dt.timedelta(days=7)
        index += 1
    return Plan(
        title="Base building (e2e)",
        rationale="Easy aerobic volume.",
        phases=[Phase(name="Base", weeks=4, focus="aerobic base")],
        weeks=weeks,
    )


def _week(messages: Sequence[Msg]) -> PlanWeek:
    start, end = _window(messages)
    return PlanWeek(index=1, start_date=start, focus="Base", sessions=_sessions(start, end))


def _adjusted(messages: Sequence[Msg]) -> Session:
    """The planned session unchanged (the task carries it as JSON)."""
    match = _PLANNED.search(_text_of(messages))
    if match is not None:
        try:
            return Session.model_validate(json.loads(match.group(1)))
        except (ValueError, ValidationError):
            pass
    return _session(dt.datetime.now(dt.UTC).date())


_PLAN_WORDS = re.compile(r"\b(plan|program|план|программ)", re.IGNORECASE)


def _chat_intent(messages: Sequence[Msg]) -> ChatIntent:
    """`wants_plan` when the athlete's last message asks for a plan, so E2E runs can reach
    the plan proposal through plain chat; otherwise `none`."""
    last = messages[-1].content if messages else ""
    return ChatIntent.WANTS_PLAN if _PLAN_WORDS.search(last) else ChatIntent.NONE


def canned_response(
    purpose: Purpose, schema: type[BaseModel] | None, messages: Sequence[Msg]
) -> Any:
    if schema is None:
        return TEXT.get(purpose, DEFAULT_TEXT)
    if schema is Plan:
        return _plan(messages)
    if schema is PlanWeek:
        return _week(messages)
    if schema is Session:
        return _adjusted(messages)
    if schema is ChatReply:
        return ChatReply(
            reply=TEXT[Purpose.CHAT_REPLY],
            checkin=None,
            profile_updates=None,
            intent=_chat_intent(messages),
            asked_topic=None,
            declined_topics=[],
            mentioned_garmin=False,
        )
    if schema is GoalAssessment:
        return GoalAssessment.model_validate(
            {
                "sport": "running",
                "target": {
                    "distance_km": 10.0,
                    "target_time_s": None,
                    "event_date": None,
                    "metric": None,
                },
                "realistic": True,
                "reason": "A steady 10 km is realistic with 3 easy runs a week.",
                "adjusted_target": None,
                "adjusted_description": None,
            }
        )
    if schema is ExerciseExplanation:
        return ExerciseExplanation(
            how_to="Move at a relaxed, conversational effort.",
            sets_reps="20-40 min",
            cues=["Relax your shoulders", "Short, light steps"],
            mistakes=["Going too fast"],
            easier="Walk-run intervals",
            harder="Add 10 minutes",
        )
    if schema is DocExtract:
        return DocExtract(
            summary=TEXT[Purpose.DOC_EXTRACT], conditions=[], constraints=[], red_flags=[]
        )
    if schema is ConstraintProposals:
        return ConstraintProposals(items=[])
    if schema is ProfileUpdates:
        return ProfileUpdates.model_validate(dict.fromkeys(ProfileUpdates.model_fields))
    if schema is CheckinExtract:
        return CheckinExtract(
            fatigue=None, soreness=None, mood=None, sleep_quality=None, pain_locations=[]
        )
    raise LookupError(f"no e2e default for {schema.__name__}")
