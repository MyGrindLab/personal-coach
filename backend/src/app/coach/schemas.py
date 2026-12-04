"""LLM output schemas owned by the coach (design 5.5). Strict mode: all fields present, nullable.

Domain-owned schemas are re-exported so callers have one import point:
`GoalAssessment` (domain.goals), `Plan`/`Session`/`PlanWeek` (domain.plans.schema),
`CheckinExtract` (domain.checkins), `ConstraintProposals` (domain.health.constraints).
"""

from __future__ import annotations

import enum

from pydantic import BaseModel, Field

from app.domain.checkins import CheckinExtract
from app.domain.goals import GoalAssessment
from app.domain.health.constraints import ConstraintProposal, ConstraintProposals
from app.domain.plans.schema import Plan, PlanWeek, Session
from app.domain.profile import ProfileUpdates


class ChatIntent(enum.StrEnum):
    NONE = "none"
    WANTS_PLAN = "wants_plan"  # asks for a (new) training plan
    SETS_GOAL = "sets_goal"  # states a concrete training goal
    PLAN_CHANGE = "plan_change"  # asks to change the existing/proposed plan


class ChatReply(BaseModel):
    """One chat turn: the reply plus everything the app needs from the same LLM call."""

    reply: str = Field(description="the message to send, in the user's language")
    checkin: CheckinExtract | None = Field(
        description="filled only if the user described how they feel today, else null"
    )
    profile_updates: ProfileUpdates | None = Field(
        description="facts the athlete explicitly stated in their last message, else null"
    )
    intent: ChatIntent = Field(description="what the athlete wants from the app")
    asked_topic: str | None = Field(
        description="snake_case topic of the one follow-up question in `reply`, else null"
    )
    declined_topics: list[str] = Field(
        description="profile fields the athlete just refused to share (field keys)"
    )
    mentioned_garmin: bool = Field(description="true if `reply` suggests connecting Garmin")


class ExerciseExplanation(BaseModel):
    how_to: str = Field(description="2-4 short steps")
    sets_reps: str = Field(description="typical sets x reps / duration for a recreational athlete")
    cues: list[str] = Field(description="2-4 technique cues")
    mistakes: list[str] = Field(description="2-4 common mistakes")
    easier: str = Field(description="an easier variant")
    harder: str = Field(description="a harder variant")


class DocExtract(BaseModel):
    summary: str = Field(description="<= 600 chars, in the user's language, facts only")
    conditions: list[str]
    constraints: list[ConstraintProposal]
    red_flags: list[str] = Field(
        description="short findings that need a doctor before training, in the user's language"
    )


LLM_SCHEMAS: tuple[type[BaseModel], ...] = (
    ChatReply,
    ExerciseExplanation,
    DocExtract,
    GoalAssessment,
    Plan,
    PlanWeek,
    Session,
    CheckinExtract,
    ConstraintProposals,
    ProfileUpdates,
)

__all__ = [
    "LLM_SCHEMAS",
    "ChatIntent",
    "ChatReply",
    "CheckinExtract",
    "ConstraintProposal",
    "ConstraintProposals",
    "DocExtract",
    "ExerciseExplanation",
    "GoalAssessment",
    "Plan",
    "PlanWeek",
    "ProfileUpdates",
    "Session",
]
