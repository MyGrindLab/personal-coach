"""HARD health constraints: storage, LLM proposals, and the `Rules` the plan validator applies.

`health_constraints.value` shapes per kind:
    max_hr_zone {"zone": 1-5} · max_hr_bpm {"bpm": int} · max_rpe {"rpe": 1-10}
    max_session_min {"minutes": int} · avoid_tag {"tag": ExerciseTag}
    avoid_exercise {"exercise_key": slug} · no_impact {} · no_training {}
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ConstraintKind,
    ConstraintSource,
    HealthConstraint,
    Physiology,
    Profile,
    User,
)
from app.domain.plans.schema import ExerciseTag, normalize_exercise_key

ConstraintKindLiteral = Literal[
    "max_hr_zone",
    "max_hr_bpm",
    "max_rpe",
    "max_session_min",
    "no_impact",
    "avoid_tag",
    "avoid_exercise",
    "no_training",
]
_TAGS: frozenset[str] = frozenset(get_args(ExerciseTag))


class ConstraintProposal(BaseModel):
    """One constraint proposed by the LLM. Only the field matching `kind` is used."""

    kind: ConstraintKindLiteral
    zone: int | None = Field(description="max_hr_zone: highest allowed HR zone 1-5")
    bpm: int | None = Field(description="max_hr_bpm: highest allowed heart rate")
    rpe: int | None = Field(description="max_rpe: highest allowed RPE 1-10")
    minutes: int | None = Field(description="max_session_min: longest allowed session")
    tag: ExerciseTag | None = Field(description="avoid_tag: banned exercise tag")
    exercise_key: str | None = Field(description="avoid_exercise: snake_case English slug")
    description: str = Field(description="short reason in the user's language, from the source")

    def to_value(self) -> dict[str, Any] | None:
        """The `value` JSON for this kind, or None if the required field is missing/invalid."""
        match self.kind:
            case "max_hr_zone":
                return {"zone": self.zone} if self.zone and 1 <= self.zone <= 5 else None
            case "max_hr_bpm":
                return {"bpm": self.bpm} if self.bpm and 60 <= self.bpm <= 230 else None
            case "max_rpe":
                return {"rpe": self.rpe} if self.rpe and 1 <= self.rpe <= 10 else None
            case "max_session_min":
                return {"minutes": self.minutes} if self.minutes and self.minutes > 0 else None
            case "avoid_tag":
                return {"tag": self.tag} if self.tag in _TAGS else None
            case "avoid_exercise":
                if not self.exercise_key:
                    return None
                return {"exercise_key": normalize_exercise_key(self.exercise_key)}
            case "no_impact" | "no_training":
                return {}


class ConstraintProposals(BaseModel):
    items: list[ConstraintProposal]


_DAY_NAMES: Mapping[str, int] = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
    "пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6,
}  # fmt: skip


def parse_available_days(raw: Any) -> frozenset[int] | None:
    """Profile `availability.days` → weekdays (Mon=0). None = unknown (no day filter).

    Accepts English names/prefixes ("mon", "Monday"), RU short names ("пн"), or ISO
    weekday ints 1-7.
    """
    if not isinstance(raw, list) or not raw:
        return None
    days: set[int] = set()
    for item in raw:
        if isinstance(item, bool):
            continue
        if isinstance(item, int) and 1 <= item <= 7:
            days.add(item - 1)
        elif isinstance(item, str):
            key = item.strip().lower()
            day = _DAY_NAMES.get(key[:3]) if key[:3] in _DAY_NAMES else _DAY_NAMES.get(key[:2])
            if day is not None:
                days.add(day)
    return frozenset(days) or None


@dataclass(frozen=True)
class Rules:
    """Everything the deterministic validator enforces, merged from active constraints."""

    max_zone: int | None = None
    max_bpm: int | None = None
    max_rpe: int | None = None
    max_minutes: int | None = None
    no_impact: bool = False
    avoid_tags: frozenset[str] = frozenset()
    avoid_exercises: frozenset[str] = frozenset()
    no_training: bool = False
    hold: bool = False
    available_days: frozenset[int] | None = None
    # zone (1-5) -> upper bpm bound, from physiology.hr_zones
    zone_upper_bpm: Mapping[int, int] = field(default_factory=dict)

    @property
    def effective_max_zone(self) -> int | None:
        """`max_zone`, tightened by `max_bpm` (the highest zone whose upper bound fits).

        Without known zone bounds a bpm cap is treated conservatively as zone 2.
        """
        zone = self.max_zone
        if self.max_bpm is not None:
            if self.zone_upper_bpm:
                fitting = [z for z, upper in self.zone_upper_bpm.items() if upper <= self.max_bpm]
                bpm_zone = max(fitting) if fitting else 1
            else:
                bpm_zone = 2
            zone = bpm_zone if zone is None else min(zone, bpm_zone)
        return zone

    @property
    def training_blocked(self) -> bool:
        return self.no_training or self.hold


def _min(current: int | None, new: Any) -> int | None:
    if not isinstance(new, int) or isinstance(new, bool):
        return current
    return new if current is None else min(current, new)


def _zone_bounds(hr_zones: Any) -> dict[int, int]:
    bounds: dict[int, int] = {}
    if isinstance(hr_zones, list):
        for item in hr_zones:
            if isinstance(item, dict):
                zone, upper = item.get("zone"), item.get("max")
                if isinstance(zone, int) and isinstance(upper, int | float):
                    bounds[zone] = int(upper)
    return bounds


def rules_from(
    constraints: Iterable[HealthConstraint],
    *,
    hold: bool = False,
    available_days: frozenset[int] | None = None,
    hr_zones: Any = None,
) -> Rules:
    max_zone = max_bpm = max_rpe = max_minutes = None
    no_impact = no_training = False
    tags: set[str] = set()
    exercises: set[str] = set()
    for c in constraints:
        if not c.active:
            continue
        value = c.value or {}
        match c.kind:
            case ConstraintKind.MAX_HR_ZONE:
                max_zone = _min(max_zone, value.get("zone"))
            case ConstraintKind.MAX_HR_BPM:
                max_bpm = _min(max_bpm, value.get("bpm"))
            case ConstraintKind.MAX_RPE:
                max_rpe = _min(max_rpe, value.get("rpe"))
            case ConstraintKind.MAX_SESSION_MIN:
                max_minutes = _min(max_minutes, value.get("minutes"))
            case ConstraintKind.NO_IMPACT:
                no_impact = True
            case ConstraintKind.AVOID_TAG:
                if isinstance(value.get("tag"), str):
                    tags.add(value["tag"])
            case ConstraintKind.AVOID_EXERCISE:
                if isinstance(value.get("exercise_key"), str):
                    exercises.add(normalize_exercise_key(value["exercise_key"]))
            case ConstraintKind.NO_TRAINING:
                no_training = True
    if no_impact:
        tags |= {"impact", "jumping"}
    return Rules(
        max_zone=max_zone,
        max_bpm=max_bpm,
        max_rpe=max_rpe,
        max_minutes=max_minutes,
        no_impact=no_impact,
        avoid_tags=frozenset(tags),
        avoid_exercises=frozenset(exercises),
        no_training=no_training,
        hold=hold,
        available_days=available_days,
        zone_upper_bpm=_zone_bounds(hr_zones),
    )


async def active_constraints(session: AsyncSession, user_id: int) -> list[HealthConstraint]:
    result = await session.scalars(
        select(HealthConstraint)
        .where(HealthConstraint.user_id == user_id, HealthConstraint.active.is_(True))
        .order_by(HealthConstraint.id)
    )
    return list(result)


async def load_rules(session: AsyncSession, user: User) -> Rules:
    constraints = await active_constraints(session, user.id)
    profile = await session.get(Profile, user.id)
    physiology = await session.get(Physiology, user.id)
    availability = (profile.data if profile else {}).get("availability") or {}
    days = parse_available_days(
        availability.get("days") if isinstance(availability, dict) else None
    )
    return rules_from(
        constraints,
        hold=user.training_hold,
        available_days=days,
        hr_zones=physiology.hr_zones if physiology else None,
    )


def describe_value(kind: ConstraintKind | str, value: Mapping[str, Any]) -> str:
    """Compact, language-neutral rendering used in prompts and violation messages."""
    match str(kind):
        case "max_hr_zone":
            return f"max HR zone {value.get('zone')}"
        case "max_hr_bpm":
            return f"max HR {value.get('bpm')} bpm"
        case "max_rpe":
            return f"max RPE {value.get('rpe')}"
        case "max_session_min":
            return f"max session {value.get('minutes')} min"
        case "avoid_tag":
            return f"no exercises tagged {value.get('tag')}"
        case "avoid_exercise":
            return f"no {value.get('exercise_key')}"
        case "no_impact":
            return "no impact (no running, jumping, plyometrics)"
        case "no_training":
            return "no training at all"
    return str(kind)


def render_constraint(constraint: HealthConstraint) -> str:
    """`<rule> — <description>` (description verbatim, as stored)."""
    rule = describe_value(constraint.kind, constraint.value or {})
    description = (constraint.description_enc or "").strip()
    return f"{rule} — {description}" if description else rule


def _same(a: HealthConstraint, kind: str, value: Mapping[str, Any]) -> bool:
    return str(a.kind) == kind and (a.value or {}) == dict(value)


async def add_proposals(
    session: AsyncSession,
    user_id: int,
    proposals: Sequence[ConstraintProposal],
    *,
    source: ConstraintSource,
    document_id: int | None = None,
) -> list[HealthConstraint]:
    """Store valid proposals as active constraints (design H3: applied immediately).

    Skips invalid ones and duplicates of an already active (kind, value).
    """
    existing = await active_constraints(session, user_id)
    added: list[HealthConstraint] = []
    for proposal in proposals:
        value = proposal.to_value()
        if value is None:
            continue
        if any(_same(c, proposal.kind, value) for c in [*existing, *added]):
            continue
        row = HealthConstraint(
            user_id=user_id,
            kind=ConstraintKind(proposal.kind),
            value=value,
            description_enc=_short(proposal.description),
            source=source,
            document_id=document_id,
            active=True,
        )
        session.add(row)
        added.append(row)
    await session.flush()
    return added


async def replace_profile_constraints(
    session: AsyncSession, user_id: int, proposals: Sequence[ConstraintProposal]
) -> list[HealthConstraint]:
    """Re-extraction from profile answers replaces earlier `profile`-sourced constraints."""
    await session.execute(
        delete(HealthConstraint).where(
            HealthConstraint.user_id == user_id,
            HealthConstraint.source == ConstraintSource.PROFILE,
        )
    )
    await session.flush()
    return await add_proposals(session, user_id, proposals, source=ConstraintSource.PROFILE)


async def add_no_training(
    session: AsyncSession,
    user_id: int,
    *,
    source: ConstraintSource,
    description: str,
    document_id: int | None = None,
) -> HealthConstraint | None:
    """Add an active `no_training` constraint unless one exists already."""
    proposal = ConstraintProposal(
        kind="no_training",
        zone=None,
        bpm=None,
        rpe=None,
        minutes=None,
        tag=None,
        exercise_key=None,
        description=description,
    )
    added = await add_proposals(
        session, user_id, [proposal], source=source, document_id=document_id
    )
    return added[0] if added else None


_WS = re.compile(r"\s+")


def _short(text: str, limit: int = 300) -> str:
    return _WS.sub(" ", text).strip()[:limit]
