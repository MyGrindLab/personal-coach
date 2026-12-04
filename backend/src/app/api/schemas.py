"""Pydantic models for the `/api/v1` contract (design section 4).

`frontend/src/api/types.ts` mirrors these 1:1; drift between the two is a bug.
Request models forbid unknown fields; response models are built by the services.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
)

from app.db.models import (
    ConstraintKind,
    ConstraintSource,
    GoalStatus,
    JobStatus,
    OnboardingState,
    SessionStatus,
)

LanguageCode = Literal["en", "ru"]
OpenAIStatus = Literal["missing", "valid", "invalid"]
GarminStatus = Literal["missing", "valid", "invalid", "expired"]
UploadKind = Literal["activity_import", "document"]
ReadinessLabel = Literal["high", "moderate", "low", "unknown"]
FactorEffect = Literal["positive", "neutral", "negative"]

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

ApiKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=512)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


def format_time(value: dt.time) -> str:
    return value.strftime("%H:%M")


def parse_hhmm(value: Any) -> dt.time:
    if not isinstance(value, str) or not _TIME_RE.match(value):
        raise ValueError("expected HH:MM")
    hours, minutes = value.split(":")
    return dt.time(int(hours), int(minutes))


def is_valid_timezone(name: str) -> bool:
    if not name or len(name) > 64:
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- me / settings ---------------------------------------------------------------


class MeUser(BaseModel):
    telegram_id: int
    first_name: str
    language: LanguageCode
    timezone: str
    morning_time: str
    weekly_summary_enabled: bool
    weekly_summary_time: str
    onboarding_state: OnboardingState
    training_hold: bool


class OpenAIConnection(BaseModel):
    status: OpenAIStatus
    last4: str | None
    model: str | None


class GarminConnection(BaseModel):
    status: GarminStatus
    last4: str | None
    key_expires_at: dt.date | None
    days_left: int | None
    last_sync_at: dt.datetime | None
    last_error: str | None


class Connections(BaseModel):
    openai: OpenAIConnection
    garmin: GarminConnection


class Me(BaseModel):
    user: MeUser
    connections: Connections


ResetScope = Literal["start_over", "delete_all"]


class ResetRequest(_Request):
    """`POST /me/reset`. `start_over` keeps the account, keys, and Garmin data (200 + `Me`);
    `delete_all` removes everything incl. the account (204)."""

    scope: ResetScope


class SettingsPatch(_Request):
    """Every field optional; an explicit `null` is rejected."""

    language: LanguageCode | None = None
    timezone: str | None = None
    morning_time: dt.time | None = None
    weekly_summary_enabled: StrictBool | None = None
    weekly_summary_time: dt.time | None = None

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value: str | None) -> str | None:
        if value is not None and not is_valid_timezone(value):
            raise ValueError("unknown IANA time zone")
        return value

    @field_validator("morning_time", "weekly_summary_time", mode="before")
    @classmethod
    def _hhmm(cls, value: Any) -> Any:
        return None if value is None else parse_hhmm(value)

    @field_validator("*", mode="after")
    @classmethod
    def _not_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("must not be null")
        return value


# --- credentials -------------------------------------------------------------------


class PutOpenAIRequest(_Request):
    api_key: ApiKey
    model: Label | None = None


class PutOpenAIResponse(BaseModel):
    status: Literal["valid"] = "valid"
    last4: str
    model: str | None


class PutGarminRequest(_Request):
    api_key: ApiKey
    key_expires_at: dt.date


class PutGarminResponse(BaseModel):
    status: Literal["valid"] = "valid"
    last4: str
    key_expires_at: dt.date


# --- jobs / uploads ---------------------------------------------------------------


class JobAccepted(BaseModel):
    job_id: int


class UploadAccepted(BaseModel):
    job_id: int
    kind: UploadKind


class JobOut(BaseModel):
    id: int
    kind: str
    status: JobStatus
    last_error: str | None


# --- profile / health ----------------------------------------------------------------


class WeeklyVolume(_Request):
    hours: float | None = Field(default=None, ge=0, le=100)
    km: float | None = Field(default=None, ge=0, le=2000)


class Availability(_Request):
    days: list[Label] | None = Field(default=None, max_length=7)
    minutes: int | None = Field(default=None, ge=0, le=1440)
    preferred_time: Label | None = None


class ProfileDataPatch(_Request):
    """Known non-sensitive profile fields (design section 3, `profiles.data`)."""

    age: int | None = Field(default=None, ge=10, le=100)
    sex: Label | None = None
    height_cm: float | None = Field(default=None, ge=100, le=250)
    weight_kg: float | None = Field(default=None, ge=25, le=300)
    sports: list[Label] | None = Field(default=None, max_length=20)
    experience: Label | None = None
    weekly_volume: WeeklyVolume | None = None
    availability: Availability | None = None
    equipment: list[Label] | None = Field(default=None, max_length=50)
    location: Label | None = None


class ProfileHealth(BaseModel):
    injuries: str | None = None
    health_issues: str | None = None
    medications: str | None = None
    preferences: str | None = None


class ProfileHealthPatch(_Request):
    injuries: ShortText | None = None
    health_issues: ShortText | None = None
    medications: ShortText | None = None
    preferences: ShortText | None = None


class ProfileOut(BaseModel):
    data: dict[str, Any]
    health: ProfileHealth
    skipped: list[str]


class ProfilePatch(_Request):
    data: ProfileDataPatch | None = None
    health: ProfileHealthPatch | None = None
    skipped: list[Label] | None = Field(default=None, max_length=50)


class ConstraintOut(BaseModel):
    id: int
    kind: ConstraintKind
    value: Any
    description: str
    source: ConstraintSource
    active: bool


class ConstraintPatch(_Request):
    active: StrictBool


# --- goals / plan ------------------------------------------------------------------------


class GoalOut(BaseModel):
    id: int
    status: GoalStatus
    sport: str
    description: str
    target: dict[str, Any]
    assessment: dict[str, Any] | None


class PlanSessionOut(BaseModel):
    id: int
    date: dt.date
    status: SessionStatus
    session: dict[str, Any]


# --- metrics / activities / readiness -------------------------------------------------


class DailyMetricOut(BaseModel):
    date: dt.date
    sleep_h: float | None
    sleep_score: int | None
    hrv_avg: float | None
    hrv_status: str | None
    bb_max: int | None
    bb_min: int | None
    resting_hr: int | None
    stress_avg: int | None
    steps: int | None
    vo2max: float | None
    weight_kg: float | None


class WeeklyLoadOut(BaseModel):
    week_start: dt.date
    duration_min: float
    distance_km: float
    sessions: int
    training_load: float | None


class ActivityOut(BaseModel):
    id: int
    start_time: dt.datetime
    sport: str
    duration_s: float | None
    distance_m: float | None
    avg_hr: int | None
    training_load: float | None


class ReadinessFactor(BaseModel):
    name: str
    value: float | str | None
    baseline: float | str | None
    effect: FactorEffect


class ReadinessOut(BaseModel):
    date: dt.date
    score: int | None
    label: ReadinessLabel
    factors: list[ReadinessFactor]
