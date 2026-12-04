"""Per-user incremental Garmin sync (design 5.8).

Calls are sequential per user; at most `MAX_CONCURRENT_SYNCS` users sync at once
per worker process. Window: the last 3 days (sleep data arrives late), extended
back to the last successful sync (capped), or a backfill (`backfill_days`, or
28 days for a user whose backfill was never completed).

Writes `daily_metrics` (only non-null values overwrite), `physiology` (unless the
user set it manually), and new `activities` (details + FIT laps/HR zones). New,
non-backfill activities that started in the last 48 h get a `post_workout_review` job.

The caller owns the transaction; everything here only flushes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Activity,
    ActivitySource,
    Credential,
    CredentialStatus,
    DailyMetric,
    JobKind,
    Physiology,
    Provider,
    SyncState,
    User,
)
from app.garmin import factory as garmin_factory
from app.garmin import mapping
from app.garmin.base import (
    GarminAuthError,
    GarminClient,
    GarminError,
    GarminNotFound,
    GarminRateLimited,
    GarminUnavailable,
)
from app.garmin.tokens import CredentialTokenStore
from app.ingest.activities import (
    ParsedActivity,
    find_duplicate,
    hr_zones_for,
    store_activity,
    user_zone,
    zone_seconds,
)
from app.ingest.errors import IngestError
from app.ingest.fit import parse_fit
from app.jobs import queue
from app.logging import get_logger

log = get_logger(__name__)

WINDOW_DAYS = 3
DEFAULT_BACKFILL_DAYS = 28
MAX_WINDOW_DAYS = 90
MAX_ACTIVITY_PAGES = 50
REVIEW_WINDOW = timedelta(hours=48)
MAX_CONCURRENT_SYNCS = 2
_ERROR_MAX_LEN = 500

_sync_slots = asyncio.Semaphore(MAX_CONCURRENT_SYNCS)


class GarminNotConnected(GarminError):
    """No Garmin credential, or it is not `valid`. Not retried."""


@dataclass
class SyncResult:
    start: date
    end: date
    backfill: bool
    metric_days: int = 0
    new_activity_ids: list[int] = field(default_factory=list)
    reviews_enqueued: int = 0


async def _optional[T](call: Awaitable[T], what: str) -> T | None:
    """Run one endpoint call; a missing or unsupported endpoint doesn't fail the whole sync.

    Auth, rate-limit and availability errors propagate (the job is retried / the key
    is marked invalid).
    """
    try:
        return await call
    except (GarminAuthError, GarminRateLimited, GarminUnavailable):
        raise
    except GarminNotFound:
        return None
    except GarminError as exc:
        log.warning("garmin.endpoint_failed", endpoint=what, error=str(exc)[:200])
        return None


def _window(
    user: User, state: SyncState, now: datetime, backfill_days: int | None
) -> tuple[date, date, bool]:
    today = now.astimezone(user_zone(user)).date()
    if backfill_days is not None:
        days, backfill = backfill_days, True
    elif not state.backfill_done:
        days, backfill = DEFAULT_BACKFILL_DAYS, True
    else:
        days, backfill = WINDOW_DAYS, False
        if state.last_success_at is not None:
            last = state.last_success_at.astimezone(user_zone(user)).date()
            days = max(days, min((today - last).days + 1, DEFAULT_BACKFILL_DAYS))
    days = max(1, min(days, MAX_WINDOW_DAYS))
    return today - timedelta(days=days - 1), today, backfill


async def _get_state(session: AsyncSession, user_id: int) -> SyncState:
    state = await session.get(SyncState, user_id)
    if state is None:
        state = SyncState(user_id=user_id)
        session.add(state)
        await session.flush()
    return state


async def _close(client: GarminClient) -> None:
    close = getattr(client, "aclose", None)
    if close is not None:
        await close()


async def sync_user(
    session: AsyncSession,
    user_id: int,
    *,
    backfill_days: int | None = None,
    now: datetime | None = None,
) -> SyncResult:
    """Sync one user. Raises `GarminNotConnected`, `GarminAuthError`, `GarminRateLimited`,
    `GarminUnavailable` (see `jobs.handlers` for how each is handled)."""
    now = now or datetime.now(UTC)
    user = await session.get(User, user_id)
    credential = await session.get(Credential, (user_id, Provider.GARMIN))
    if user is None or credential is None or credential.status is not CredentialStatus.VALID:
        raise GarminNotConnected("Garmin is not connected")
    state = await _get_state(session, user_id)
    start, end, backfill = _window(user, state, now, backfill_days)
    result = SyncResult(start=start, end=end, backfill=backfill)

    async with _sync_slots:
        client = garmin_factory.build(credential.secret_enc, CredentialTokenStore(session, user_id))
        try:
            result.metric_days = await _sync_metrics(session, client, user_id, start, end)
            await _sync_physiology(session, client, user_id)
            await _sync_activities(session, client, user, start, now, backfill, result)
        finally:
            await _close(client)

    state.last_sync_at = now
    state.last_success_at = now
    state.last_error = None
    if backfill:
        state.backfill_done = True
    await session.flush()
    log.info(
        "garmin.synced",
        user_id=user_id,
        start=start.isoformat(),
        end=end.isoformat(),
        backfill=backfill,
        metric_days=result.metric_days,
        new_activities=len(result.new_activity_ids),
        reviews=result.reviews_enqueued,
    )
    return result


# --- daily metrics ---------------------------------------------------------------------


async def _sync_metrics(
    session: AsyncSession, client: GarminClient, user_id: int, start: date, end: date
) -> int:
    rows: dict[date, mapping.MetricRow] = {}
    raws: dict[date, dict[str, Any]] = {}

    def keep_raw(source: str, per_day: dict[date, Any]) -> None:
        for day, record in per_day.items():
            raws.setdefault(day, {})[source] = record

    for day in mapping.iter_days(start, end):
        hrv = await _optional(client.hrv(day), "hrv")
        sleep = await _optional(client.daily_sleep(day), "sleep")
        # HRV endpoint first: its `lastNightAvg` beats the sleep payload's overnight HRV.
        mapping.merge_rows(rows, {day: mapping.map_hrv(hrv)})
        mapping.merge_rows(rows, {day: mapping.map_sleep(sleep)})
        if hrv:
            keep_raw("hrv", {day: mapping.trim_raw(hrv)})
        if sleep:
            keep_raw("sleep", {day: mapping.trim_raw(sleep)})

    summaries = await _optional(client.daily_summaries(start, end), "daily_summaries")
    mapping.merge_rows(rows, mapping.map_daily_summaries(summaries))
    keep_raw("daily_summary", mapping.raw_by_day(summaries, "data"))

    body_battery = await _optional(client.body_battery(start, end), "body_battery")
    mapping.merge_rows(rows, mapping.map_body_battery(body_battery))
    keep_raw("body_battery", mapping.raw_by_day(body_battery, "data", "dailyReports"))

    stress = await _optional(client.stress(start, end), "stress")
    mapping.merge_rows(rows, mapping.map_stress(stress))
    keep_raw("stress", mapping.raw_by_day(stress, "data", "values"))

    vo2max = await _optional(client.vo2max(start, end), "vo2max")
    mapping.merge_rows(rows, mapping.map_vo2max(vo2max))
    keep_raw("vo2max", mapping.raw_by_day(vo2max, "data"))

    written = 0
    for day in sorted(set(rows) | set(raws)):
        if day < start or day > end:
            continue
        row = rows.get(day, {})
        raw = raws.get(day, {})
        if not row and not raw:
            continue
        metric = await session.get(DailyMetric, (user_id, day))
        if metric is None:
            metric = DailyMetric(user_id=user_id, date=day, raw={})
            session.add(metric)
        for column, value in row.items():
            setattr(metric, column, value)
        metric.raw = {**(metric.raw or {}), **raw}  # reassign: JSONB isn't mutation-tracked
        written += 1
    await session.flush()
    return written


# --- physiology ------------------------------------------------------------------------


async def _sync_physiology(session: AsyncSession, client: GarminClient, user_id: int) -> None:
    mapped = mapping.map_hr_zones(await _optional(client.hr_zones(), "hr_zones"))
    if mapped is None:
        return
    physiology = await session.get(Physiology, user_id)
    if physiology is None:
        physiology = Physiology(user_id=user_id)
        session.add(physiology)
    elif physiology.source not in (None, "garmin"):
        return  # the user's own numbers win
    for column, value in mapped.items():
        if value is not None:
            setattr(physiology, column, value)
    physiology.source = "garmin"
    await session.flush()


# --- activities ------------------------------------------------------------------------


async def _fit_details(client: GarminClient, external_id: str) -> ParsedActivity | None:
    try:
        payload = await client.activity_fit(external_id)
        return await asyncio.to_thread(parse_fit, payload)
    except (GarminAuthError, GarminRateLimited, GarminUnavailable):
        raise
    except (GarminError, IngestError) as exc:
        log.info("garmin.fit_unavailable", activity=external_id, error=str(exc)[:200])
        return None


def _merge_fit(
    parsed: ParsedActivity, fit: ParsedActivity, zones: list[dict[str, Any]] | None
) -> None:
    parsed.laps = parsed.laps or fit.laps
    for name in ("duration_s", "distance_m", "avg_hr", "max_hr", "avg_speed", "elev_gain_m"):
        if getattr(parsed, name) is None:
            setattr(parsed, name, getattr(fit, name))
    if parsed.hr_zone_s is None:
        parsed.hr_zone_s = zone_seconds(fit.hr_samples, zones)


async def maybe_enqueue_review(
    session: AsyncSession, activity: Activity, *, now: datetime, backfill: bool
) -> bool:
    """`post_workout_review {activity_id}` for a fresh activity (not during a backfill)."""
    if backfill or activity.start_time < now - REVIEW_WINDOW or activity.start_time > now:
        return False
    await queue.enqueue(
        session,
        JobKind.POST_WORKOUT_REVIEW,
        user_id=activity.user_id,
        payload={"activity_id": activity.id},
    )
    return True


async def _sync_activities(
    session: AsyncSession,
    client: GarminClient,
    user: User,
    start: date,
    now: datetime,
    backfill: bool,
    result: SyncResult,
) -> None:
    zone = user_zone(user)
    start_dt = datetime.combine(start, time.min, tzinfo=zone)
    zones = await hr_zones_for(session, user.id)
    cursor: str | None = None
    for _page in range(MAX_ACTIVITY_PAGES):
        page = await client.activities(start_dt, now, cursor=cursor)
        for item in page.items:
            await _sync_one_activity(session, client, user, item, zones, now, backfill, result)
        if not page.next_cursor or not page.items:
            break
        cursor = page.next_cursor


async def _sync_one_activity(
    session: AsyncSession,
    client: GarminClient,
    user: User,
    item: dict[str, Any],
    zones: list[dict[str, Any]] | None,
    now: datetime,
    backfill: bool,
    result: SyncResult,
) -> None:
    external_id = mapping.activity_id(item)
    start_time = mapping.activity_start(item)
    if external_id is None or start_time is None:
        return
    # Cheap dedupe before fetching details + FIT (also catches an earlier upload).
    duplicate = await find_duplicate(
        session,
        user.id,
        source=ActivitySource.GARMIN,
        start_time=start_time,
        sport=mapping.activity_sport(item),
        external_id=external_id,
    )
    if duplicate is not None:
        return
    details = await _optional(client.activity(external_id), "activity")
    parsed = mapping.map_activity(item, details)
    if parsed is None:
        return
    fit = await _fit_details(client, external_id)
    if fit is not None:
        _merge_fit(parsed, fit, zones)
    stored = await store_activity(session, user, ActivitySource.GARMIN, parsed)
    if not stored.created:
        return
    result.new_activity_ids.append(stored.activity.id)
    if await maybe_enqueue_review(session, stored.activity, now=now, backfill=backfill):
        result.reviews_enqueued += 1


# --- failure bookkeeping (called by the job handler in the failure transaction) ---------


async def record_failure(
    session: AsyncSession, user_id: int, error: str, *, now: datetime | None = None
) -> None:
    state = await _get_state(session, user_id)
    state.last_sync_at = now or datetime.now(UTC)
    state.last_error = error[:_ERROR_MAX_LEN]
    await session.flush()


async def mark_credential_invalid(session: AsyncSession, user_id: int, error: str) -> bool:
    """Set the Garmin credential `invalid`. True if it was `valid` before (notify the user once)."""
    credential = await session.get(Credential, (user_id, Provider.GARMIN))
    if credential is None:
        return False
    was_valid = credential.status is CredentialStatus.VALID
    credential.status = CredentialStatus.INVALID
    credential.last_error = error[:_ERROR_MAX_LEN]
    credential.bearer_enc = None
    credential.bearer_expires_at = None
    await session.flush()
    return was_valid
