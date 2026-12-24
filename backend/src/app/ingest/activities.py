"""Normalized activities shared by the Garmin sync and file uploads.

Every source (Garmin API, FIT/GPX/TCX/CSV files) produces a `ParsedActivity`;
`store_activity` dedupes it and inserts an `activities` row:

1. same `(user, source, external_id)`  -> already stored
2. same `(user, file_sha256)`          -> the same file was uploaded before
3. same sport family and `start_time` within +-60 s, any source -> cross-source duplicate
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Activity,
    ActivitySource,
    Physiology,
    PlanSession,
    SessionStatus,
    User,
)

DEDUPE_WINDOW = timedelta(seconds=60)
_SPORT_MAX_LEN = 64

# Coarse sport families. Keys are matched as substrings of the normalized raw sport
# (Garmin typeKey, FIT sport enum name, GPX/TCX type, CSV "Activity Type", plan session sport).
_SPORT_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("strength", ("strength", "weight", "gym", "силов")),
    ("swimming", ("swim", "плав")),
    ("cycling", ("cycl", "bik", "ride", "spin", "вело")),
    ("running", ("run", "jog", "treadmill", "бег")),
    ("hiking", ("hik", "поход")),
    ("walking", ("walk", "ходьб")),
    ("rowing", ("row", "гребл", "гребн")),
    ("skiing", ("ski", "лыж")),
    ("yoga", ("yoga", "pilates", "йога", "mobility", "stretch")),
)


def normalize_sport(raw: str | None) -> str | None:
    """Map any source's sport label to a coarse family (`running`, `cycling`, ...).

    Unknown labels are kept (snake_case, truncated); empty -> None.
    """
    if raw is None:
        return None
    label = re.sub(r"[^\w]+", "_", raw.strip().lower()).strip("_")
    if not label:
        return None
    for family, needles in _SPORT_FAMILIES:
        if any(needle in label for needle in needles):
            return family
    return label[:_SPORT_MAX_LEN]


def as_utc(value: datetime) -> datetime:
    """Naive datetimes from files are taken as UTC (FIT/GPX/TCX all use UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def user_zone(user: User | None) -> ZoneInfo:
    try:
        return ZoneInfo(user.timezone) if user is not None else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


@dataclass
class ParsedActivity:
    start_time: datetime
    sport: str | None = None
    duration_s: float | None = None
    distance_m: float | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    avg_speed: float | None = None  # m/s
    elev_gain_m: float | None = None
    training_load: float | None = None
    aerobic_te: float | None = None
    anaerobic_te: float | None = None
    hr_zone_s: list[float] | None = None
    laps: list[dict[str, Any]] | None = None
    raw: dict[str, Any] | None = None
    external_id: str | None = None
    file_sha256: str | None = None
    # (unix seconds, bpm) samples; used for HR-zone seconds, never stored.
    hr_samples: list[tuple[float, int]] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self.start_time = as_utc(self.start_time)
        self.sport = normalize_sport(self.sport)


# --- HR zones -----------------------------------------------------------------


def zone_seconds(
    samples: Sequence[tuple[float, int]], zones: Sequence[dict[str, Any]] | None
) -> list[float] | None:
    """Seconds spent in zones 1..5 from `(t, bpm)` samples and `physiology.hr_zones`.

    Each sample counts for the gap to the next one (capped at 30 s so pauses don't
    inflate a zone). Below zone 1 is ignored; above zone 5 counts as zone 5.
    """
    floors = _zone_floors(zones)
    if floors is None or len(samples) < 2:
        return None
    totals = [0.0] * 5
    ordered = sorted(samples)
    for (t0, bpm), (t1, _next) in itertools.pairwise(ordered):
        gap = min(max(t1 - t0, 0.0), 30.0)
        zone = _zone_index(bpm, floors)
        if zone is not None:
            totals[zone] += gap
    return [round(value, 1) for value in totals]


def _zone_floors(zones: Sequence[dict[str, Any]] | None) -> list[float] | None:
    if not zones:
        return None
    floors: dict[int, float] = {}
    for entry in zones:
        try:
            floors[int(entry["zone"])] = float(entry["min"])
        except (KeyError, TypeError, ValueError):
            continue
    if sorted(floors) != [1, 2, 3, 4, 5]:
        return None
    return [floors[i] for i in range(1, 6)]


def _zone_index(bpm: int, floors: list[float]) -> int | None:
    if bpm < floors[0]:
        return None
    index = 0
    for i, floor in enumerate(floors):
        if bpm >= floor:
            index = i
    return index


async def hr_zones_for(session: AsyncSession, user_id: int) -> list[dict[str, Any]] | None:
    physiology = await session.get(Physiology, user_id)
    return physiology.hr_zones if physiology is not None else None


# --- storage ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoreResult:
    activity: Activity
    created: bool


async def find_duplicate(
    session: AsyncSession,
    user_id: int,
    *,
    source: ActivitySource,
    start_time: datetime,
    sport: str | None,
    external_id: str | None = None,
    file_sha256: str | None = None,
) -> Activity | None:
    found: Activity | None
    if external_id is not None:
        found = await session.scalar(
            select(Activity).where(
                Activity.user_id == user_id,
                Activity.source == source,
                Activity.external_id == external_id,
            )
        )
        if found is not None:
            return found
    if file_sha256 is not None:
        found = await session.scalar(
            select(Activity).where(Activity.user_id == user_id, Activity.file_sha256 == file_sha256)
        )
        if found is not None:
            return found
    start = as_utc(start_time)
    candidates = await session.scalars(
        select(Activity)
        .where(
            Activity.user_id == user_id,
            Activity.start_time >= start - DEDUPE_WINDOW,
            Activity.start_time <= start + DEDUPE_WINDOW,
        )
        .order_by(Activity.id)
    )
    family = normalize_sport(sport)
    for candidate in candidates:
        # A missing sport (e.g. a GPX without <type>) matches any sport.
        if family is None or candidate.sport is None or candidate.sport == family:
            return candidate
    return None


async def store_activity(
    session: AsyncSession,
    user: User,
    source: ActivitySource,
    parsed: ParsedActivity,
) -> StoreResult:
    """Insert `parsed` unless it is a duplicate; marks the matching plan session done."""
    existing = await find_duplicate(
        session,
        user.id,
        source=source,
        start_time=parsed.start_time,
        sport=parsed.sport,
        external_id=parsed.external_id,
        file_sha256=parsed.file_sha256,
    )
    if existing is not None:
        return StoreResult(existing, created=False)
    if parsed.hr_zone_s is None and parsed.hr_samples:
        parsed.hr_zone_s = zone_seconds(parsed.hr_samples, await hr_zones_for(session, user.id))
    activity = Activity(
        user_id=user.id,
        source=source,
        external_id=parsed.external_id,
        start_time=parsed.start_time,
        sport=parsed.sport,
        duration_s=parsed.duration_s,
        distance_m=parsed.distance_m,
        avg_hr=parsed.avg_hr,
        max_hr=parsed.max_hr,
        avg_speed=parsed.avg_speed,
        elev_gain_m=parsed.elev_gain_m,
        training_load=parsed.training_load,
        aerobic_te=parsed.aerobic_te,
        anaerobic_te=parsed.anaerobic_te,
        hr_zone_s=parsed.hr_zone_s,
        laps=parsed.laps,
        raw=parsed.raw,
        file_sha256=parsed.file_sha256,
    )
    session.add(activity)
    await session.flush()
    await match_plan_session(session, user, activity)
    return StoreResult(activity, created=True)


async def match_plan_session(session: AsyncSession, user: User, activity: Activity) -> None:
    """The planned session on the activity's local date with the same sport becomes `done`."""
    local_date = activity.start_time.astimezone(user_zone(user)).date()
    planned = await session.scalars(
        select(PlanSession)
        .where(
            PlanSession.user_id == user.id,
            PlanSession.date == local_date,
            PlanSession.status == SessionStatus.PLANNED,
            PlanSession.activity_id.is_(None),
        )
        .order_by(PlanSession.id)
    )
    for row in planned:
        sport = row.payload.get("sport") if isinstance(row.payload, dict) else None
        if activity.sport is not None and normalize_sport(sport) == activity.sport:
            row.status = SessionStatus.DONE
            row.activity_id = activity.id
            await session.flush()
            return
