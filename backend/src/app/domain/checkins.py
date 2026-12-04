"""Daily check-ins: the LLM extraction schema and storage (text encrypted)."""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Checkin


class CheckinExtract(BaseModel):
    """1-10 scales or null when the user didn't say; pain_locations in the user's words."""

    fatigue: int | None = Field(description="1 fresh - 10 exhausted")
    soreness: int | None = Field(description="1 none - 10 severe")
    mood: int | None = Field(description="1 very low - 10 great")
    sleep_quality: int | None = Field(description="1 terrible - 10 great")
    pain_locations: list[str]

    @field_validator("fatigue", "soreness", "mood", "sleep_quality")
    @classmethod
    def _scale(cls, value: int | None) -> int | None:
        return None if value is None else max(1, min(10, value))

    def is_empty(self) -> bool:
        return not self.pain_locations and all(
            v is None for v in (self.fatigue, self.soreness, self.mood, self.sleep_quality)
        )


async def record(
    session: AsyncSession,
    user_id: int,
    local_date: dt.date,
    text: str,
    parsed: CheckinExtract | None,
    *,
    red_flag: bool = False,
) -> Checkin:
    row = Checkin(
        user_id=user_id,
        local_date=local_date,
        text_enc=text,
        parsed=parsed.model_dump(mode="json") if parsed is not None else None,
        red_flag=red_flag,
    )
    session.add(row)
    await session.flush()
    return row


async def latest_on(session: AsyncSession, user_id: int, day: dt.date) -> Checkin | None:
    row: Checkin | None = await session.scalar(
        select(Checkin)
        .where(Checkin.user_id == user_id, Checkin.local_date == day)
        .order_by(Checkin.created_at.desc(), Checkin.id.desc())
        .limit(1)
    )
    return row


async def recent(session: AsyncSession, user_id: int, limit: int = 7) -> list[Checkin]:
    result = await session.scalars(
        select(Checkin)
        .where(Checkin.user_id == user_id)
        .order_by(Checkin.local_date.desc(), Checkin.id.desc())
        .limit(limit)
    )
    return list(result)


def has_pain(row: Checkin | None) -> bool:
    if row is None:
        return False
    locations = (row.parsed or {}).get("pain_locations")
    return isinstance(locations, list) and bool(locations)
