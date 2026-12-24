"""Plan schema (design 5.6). Shared by the LLM (structured output) and storage.

OpenAI strict mode needs every field present, so optional values are nullable and there
are no defaults or numeric bounds in the JSON schema; out-of-range numbers are clamped by
validators after parsing. Persist with `model_dump(mode="json", by_alias=True)` (the pace
range uses the key `from`, matching the frontend `Session` type).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SessionType = Literal["easy", "long", "interval", "tempo", "strength", "mobility", "rest", "cross"]
ExerciseTag = Literal[
    "impact", "spinal_load", "overhead", "jumping", "high_intensity", "heavy_lifting", "balance"
]
BlockKind = Literal["warmup", "main", "cooldown"]

EXERCISE_KEY_MAX = 40
_KEY_BAD = re.compile(r"[^a-z0-9_]+")


def normalize_exercise_key(raw: str) -> str:
    """snake_case ASCII slug, at most 40 chars (fits `ex:<key>` in a 64-byte callback)."""
    slug = _KEY_BAD.sub("_", raw.strip().lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)[:EXERCISE_KEY_MAX].rstrip("_")
    return slug or "exercise"


def _clamp(value: int | None, low: int, high: int) -> int | None:
    if value is None:
        return None
    return max(low, min(high, value))


class Exercise(BaseModel):
    exercise_key: str = Field(description="snake_case English slug, <= 40 chars, stable")
    name: str = Field(description="exercise name in the user's language")
    sets: int | None
    reps: int | None
    duration_s: int | None
    rest_s: int | None
    load_hint: str | None
    tags: list[ExerciseTag]

    @field_validator("exercise_key")
    @classmethod
    def _slug(cls, value: str) -> str:
        return normalize_exercise_key(value)


class SessionBlock(BaseModel):
    kind: BlockKind
    description: str
    repeats: int | None
    exercises: list[Exercise]


class PaceRange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: float = Field(alias="from", description="min/km, faster end, e.g. 5.5 = 5:30")
    to: float = Field(description="min/km, slower end")


class Intensity(BaseModel):
    hr_zone: int | None = Field(description="1-5 or null")
    pace_min_km: PaceRange | None
    rpe: int | None = Field(description="1-10 or null")

    @field_validator("hr_zone")
    @classmethod
    def _zone(cls, value: int | None) -> int | None:
        return _clamp(value, 1, 5)

    @field_validator("rpe")
    @classmethod
    def _rpe(cls, value: int | None) -> int | None:
        return _clamp(value, 1, 10)


class Session(BaseModel):
    date: dt.date
    sport: str = Field(description="e.g. running, cycling, swimming, strength, mobility, rest")
    type: SessionType
    title: str
    duration_min: int
    intensity: Intensity
    blocks: list[SessionBlock]
    why: str = Field(description="one short sentence")

    @field_validator("duration_min")
    @classmethod
    def _duration(cls, value: int) -> int:
        return max(0, value)

    def exercises(self) -> list[Exercise]:
        return [exercise for block in self.blocks for exercise in block.exercises]

    def to_payload(self) -> dict[str, object]:
        return self.model_dump(mode="json", by_alias=True)


class Phase(BaseModel):
    name: str
    weeks: int
    focus: str


class PlanWeek(BaseModel):
    index: int
    start_date: dt.date
    focus: str
    sessions: list[Session]


class Plan(BaseModel):
    title: str
    rationale: str
    phases: list[Phase]
    weeks: list[PlanWeek] = Field(description="detailed weeks (the next 2 only)")

    def sessions(self) -> list[Session]:
        return [s for week in self.weeks for s in week.sessions]

    def to_payload(self) -> dict[str, object]:
        return self.model_dump(mode="json", by_alias=True)
