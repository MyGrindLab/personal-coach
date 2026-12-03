"""LLM output schemas owned by the coach (design 5.5). Strict mode: all fields present, nullable.

Domain-owned schemas are re-exported so callers have one import point:
`GoalAssessment` (domain.goals), `Plan`/`Session`/`PlanWeek` (domain.plans.schema),
`CheckinExtract` (domain.checkins), `ConstraintProposals` (domain.health.constraints).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.domain.checkins import CheckinExtract
from app.domain.goals import GoalAssessment
from app.domain.health.constraints import ConstraintProposal, ConstraintProposals
from app.domain.plans.schema import Plan, PlanWeek, Session


class ChatReply(BaseModel):
    reply: str = Field(description="the message to send, in the user's language")
    checkin: CheckinExtract | None = Field(
        description="filled only if the user described how they feel today, else null"
    )
    plan_change_request: bool = Field(
        description="true if the user asks to change their training plan"
    )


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
)

__all__ = [
    "LLM_SCHEMAS",
    "ChatReply",
    "CheckinExtract",
    "ConstraintProposal",
    "ConstraintProposals",
    "DocExtract",
    "ExerciseExplanation",
    "GoalAssessment",
    "Plan",
    "PlanWeek",
    "Session",
]
