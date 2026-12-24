"""Defensive mapping of Garmin Personal API JSON to `daily_metrics` / `activities` / `physiology`.

Response shapes are only partly documented (design H6). Every field is optional;
each metric is looked up under several plausible key paths (Garmin Connect web
naming), and anything unrecognised maps to None instead of failing. The assumed
paths are listed next to each mapper; replace them with captured real responses
in `tests/fixtures/garmin/` when available.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.ingest.activities import ParsedActivity

MetricRow = dict[str, Any]
"""Column name -> value for one `daily_metrics` row (only non-null values)."""

_RAW_LIST_MAX = 20  # long arrays (sleep levels, HRV readings, BB samples) are trimmed in `raw`


# --- generic helpers -------------------------------------------------------------


def dig(node: Any, path: str) -> Any:
    """`dig(x, "a.b.c")` -> x["a"]["b"]["c"] or None."""
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def first(node: Any, *paths: str) -> Any:
    for path in paths:
        value = dig(node, path)
        if value is not None:
            return value
    return None


def num(value: Any) -> float | None:
    if isinstance(value, dict):  # {"value": 82, "qualifierKey": "GOOD"}
        value = value.get("value")
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def integer(value: Any) -> int | None:
    number = num(value)
    return round(number) if number is not None else None


def parse_day(value: Any) -> date | None:
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def parse_time(value: Any) -> datetime | None:
    """`"2024-05-01 06:00:00"` / ISO (taken as UTC when naive) / epoch milliseconds."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        seconds = value / 1000 if value > 10**11 else value
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace(" ", "T").replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return None


def trim_raw(value: Any, depth: int = 0) -> Any:
    """A JSON-safe copy with long arrays cut, so `raw` columns stay small."""
    if depth > 6:
        return None
    if isinstance(value, dict):
        return {str(k): trim_raw(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > _RAW_LIST_MAX:
            return {"_trimmed": len(value)}
        return [trim_raw(v, depth + 1) for v in value]
    return value


def _records(data: Any, *wrappers: str) -> Iterator[dict[str, Any]]:
    """A list of dicts, possibly wrapped in an object under one of `wrappers`."""
    if isinstance(data, dict):
        for key in wrappers:
            inner = data.get(key)
            if isinstance(inner, list):
                data = inner
                break
        else:
            data = [data]
    if isinstance(data, list):
        yield from (item for item in data if isinstance(item, dict))


def _day_of(record: dict[str, Any], *extra_paths: str) -> date | None:
    return parse_day(first(record, "calendarDate", "date", "summaryDate", *extra_paths))


def _compact(row: MetricRow) -> MetricRow:
    return {key: value for key, value in row.items() if value is not None}


# --- daily metrics -----------------------------------------------------------------


def map_sleep(data: Any) -> MetricRow:
    """GET /sleep-service/sleep/dailySleep?date=D.

    Assumed: `dailySleepDTO.{sleepTimeSeconds, sleepScores.overall.value, averageSpO2Value}`
    (or the same keys at top level), plus top-level `restingHeartRate`, `avgOvernightHrv`.
    """
    if not isinstance(data, dict):
        return {}
    dto = data.get("dailySleepDTO") if isinstance(data.get("dailySleepDTO"), dict) else data
    return _compact(
        {
            "sleep_s": integer(first(dto, "sleepTimeSeconds", "totalSleepSeconds")),
            "sleep_score": integer(
                first(dto, "sleepScores.overall", "sleepScore", "overallSleepScore")
            ),
            "spo2_avg": num(first(dto, "averageSpO2Value", "avgSpO2")),
            "resting_hr": integer(
                first(data, "restingHeartRate", "dailySleepDTO.restingHeartRate")
            ),
            "hrv_avg": num(first(data, "avgOvernightHrv")),
        }
    )


def map_hrv(data: Any) -> MetricRow:
    """GET /hrv-service/hrv/D. Assumed: `hrvSummary.{lastNightAvg, status}` (or top level)."""
    if not isinstance(data, dict):
        return {}
    summary = data.get("hrvSummary") if isinstance(data.get("hrvSummary"), dict) else data
    status = first(summary, "status", "hrvStatus")
    return _compact(
        {
            "hrv_avg": num(first(summary, "lastNightAvg", "lastNightAverage", "avgHrv")),
            "hrv_status": str(status)[:32] if isinstance(status, str) and status else None,
        }
    )


def _bb_levels(samples: Any) -> list[float]:
    """`bodyBatteryValuesArray`: `[[ts, level], ...]` or `[[ts, "MEASURED", level, v], ...]`."""
    levels: list[float] = []
    for sample in samples if isinstance(samples, list) else []:
        if not isinstance(sample, list) or len(sample) < 2:
            continue
        for candidate in sample[1:3]:
            value = num(candidate)
            if value is not None and 0 <= value <= 100:
                levels.append(value)
                break
    return levels


def map_body_battery(data: Any) -> dict[date, MetricRow]:
    """GET /wellness-service/wellness/bodyBattery/reports/daily?startDate&endDate.

    Assumed: a list of `{date|calendarDate, bodyBatteryValuesArray, charged, drained}`;
    explicit `highest/lowest`-style keys win over the sample array.
    """
    out: dict[date, MetricRow] = {}
    for record in _records(data, "data", "dailyReports", "bodyBattery"):
        day = _day_of(record)
        if day is None:
            continue
        levels = _bb_levels(record.get("bodyBatteryValuesArray"))
        high = first(record, "bodyBatteryHighestValue", "highest", "maxBodyBattery", "max")
        low = first(record, "bodyBatteryLowestValue", "lowest", "minBodyBattery", "min")
        out[day] = _compact(
            {
                "bb_max": integer(high)
                if num(high) is not None
                else integer(max(levels, default=None)),
                "bb_min": integer(low)
                if num(low) is not None
                else integer(min(levels, default=None)),
            }
        )
    return out


def map_stress(data: Any) -> dict[date, MetricRow]:
    """GET /usersummary-service/stats/stress/daily/S/E.

    Assumed: a list of `{calendarDate, values: {overallStressLevel}}` (or flat
    `averageStressLevel` / `avgStressLevel`). Negative values mean "no data".
    """
    out: dict[date, MetricRow] = {}
    for record in _records(data, "data", "values"):
        day = _day_of(record)
        if day is None:
            continue
        level = num(
            first(
                record,
                "values.overallStressLevel",
                "values.avgStressLevel",
                "overallStressLevel",
                "averageStressLevel",
                "avgStressLevel",
            )
        )
        out[day] = _compact(
            {"stress_avg": round(level) if level is not None and level >= 0 else None}
        )
    return out


def map_daily_summaries(data: Any) -> dict[date, MetricRow]:
    """GET /usersummary-service/v2/dailysummaries?startDate&endDate.

    Documented: `{"data": [{"calendarDate", "movement": {"steps"}}]}`. Assumed
    extras: `heartRate.restingValue`, `stress.averageLevel`, `bodyBattery.{highest,lowest}`,
    `spo2.average`, plus flat Connect-web names (`totalSteps`, `restingHeartRate`, ...).
    """
    out: dict[date, MetricRow] = {}
    for record in _records(data, "data"):
        day = _day_of(record)
        if day is None:
            continue
        stress = num(first(record, "stress.averageLevel", "stress.avgLevel", "averageStressLevel"))
        out[day] = _compact(
            {
                "steps": integer(first(record, "movement.steps", "totalSteps", "steps")),
                "resting_hr": integer(
                    first(
                        record,
                        "heartRate.restingValue",
                        "heartRate.restingHeartRate",
                        "heartRate.resting",
                        "restingHeartRate",
                    )
                ),
                "stress_avg": round(stress) if stress is not None and stress >= 0 else None,
                "bb_max": integer(
                    first(
                        record, "bodyBattery.highest", "bodyBattery.max", "bodyBatteryHighestValue"
                    )
                ),
                "bb_min": integer(
                    first(record, "bodyBattery.lowest", "bodyBattery.min", "bodyBatteryLowestValue")
                ),
                "spo2_avg": num(first(record, "spo2.average", "averageSpo2", "avgSpo2")),
            }
        )
    return out


def map_vo2max(data: Any) -> dict[date, MetricRow]:
    """GET /metrics-service/metrics/maxmet/daily/S/E.

    Assumed: a list of `{generic|running|cycling: {calendarDate, vo2MaxPreciseValue,
    vo2MaxValue}}` (generic preferred) or flat records with the same keys.
    """
    out: dict[date, MetricRow] = {}
    for record in _records(data, "data"):
        for block in (record.get("generic"), record.get("running"), record.get("cycling"), record):
            if not isinstance(block, dict):
                continue
            value = num(first(block, "vo2MaxPreciseValue", "vo2MaxValue", "vo2Max"))
            day = _day_of(block) or _day_of(record)
            if value is not None and day is not None:
                out.setdefault(day, {"vo2max": round(value, 1)})
                break
    return out


def merge_rows(target: dict[date, MetricRow], rows: dict[date, MetricRow]) -> None:
    """Later sources only fill gaps (they never overwrite an earlier, more specific value)."""
    for day, row in rows.items():
        current = target.setdefault(day, {})
        for key, value in row.items():
            current.setdefault(key, value)


# --- physiology ----------------------------------------------------------------------


def map_hr_zones(data: Any) -> dict[str, Any] | None:
    """GET /biometric-service/heartRateZones/v2.

    Assumed: a list of `{sport, zone1Floor..zone5Floor, maxHeartRateUsed,
    restingHeartRateUsed, lactateThresholdHeartRateUsed}`; the `DEFAULT` (or
    sport-less) entry is preferred. Returns physiology columns or None.
    """
    records = list(_records(data, "zones", "data", "heartRateZones"))
    if not records:
        return None
    preferred = next(
        (r for r in records if str(r.get("sport") or "DEFAULT").upper() == "DEFAULT"), records[0]
    )
    floors = [integer(preferred.get(f"zone{i}Floor")) for i in range(1, 6)]
    max_hr = integer(first(preferred, "maxHeartRateUsed", "maxHeartRate"))
    zones: list[dict[str, Any]] | None = None
    if all(f is not None for f in floors):
        bounds = [int(f) for f in floors if f is not None]
        upper = [*(b - 1 for b in bounds[1:]), max_hr or bounds[-1] + 20]
        zones = [{"zone": i + 1, "min": bounds[i], "max": upper[i]} for i in range(5)]
    result = {
        "max_hr": max_hr,
        "resting_hr": integer(first(preferred, "restingHeartRateUsed", "restingHeartRate")),
        "lthr": integer(
            first(preferred, "lactateThresholdHeartRateUsed", "lactateThresholdHeartRate")
        ),
        "hr_zones": zones,
    }
    return result if any(v is not None for v in result.values()) else None


# --- activities ----------------------------------------------------------------------


def activity_id(summary: dict[str, Any]) -> str | None:
    value = summary.get("activityId")
    if isinstance(value, bool) or value is None:
        return None
    text = str(value)
    return text if text.isdecimal() else None


def activity_start(summary: dict[str, Any]) -> datetime | None:
    return parse_time(
        first(
            summary,
            "startTimeGMT",
            "beginTimestamp",
            "summaryDTO.startTimeGMT",
            "startTimeInSeconds",
        )
    )


def activity_sport(summary: dict[str, Any]) -> str | None:
    value = first(summary, "activityType.typeKey", "activityTypeDTO.typeKey", "activityType")
    return value if isinstance(value, str) else None


def _zone_times(record: dict[str, Any]) -> list[float] | None:
    values = [num(record.get(f"hrTimeInZone_{i}")) for i in range(1, 6)]
    if all(v is None for v in values):
        return None
    return [round(v or 0.0, 1) for v in values]


def map_activity(
    summary: dict[str, Any], details: dict[str, Any] | None = None
) -> ParsedActivity | None:
    """Search-list item (+ optional `activity(id)` details) -> `ParsedActivity`.

    Assumed keys (search item; details use the same names under `summaryDTO`):
    `activityId`, `startTimeGMT` ("YYYY-MM-DD HH:MM:SS", UTC) or `beginTimestamp` (ms),
    `activityType.typeKey`, `duration`/`movingDuration` (s), `distance` (m),
    `averageHR`, `maxHR`, `averageSpeed` (m/s), `elevationGain` (m),
    `activityTrainingLoad`, `aerobicTrainingEffect`, `anaerobicTrainingEffect`,
    `hrTimeInZone_1..5` (s).
    """
    dto_value = details.get("summaryDTO") if details else None
    dto: dict[str, Any] = dto_value if isinstance(dto_value, dict) else {}
    merged: dict[str, Any] = {**dto, **{k: v for k, v in summary.items() if v is not None}}
    if details:
        type_dto = details.get("activityTypeDTO")
        if isinstance(type_dto, dict) and "activityType" not in merged:
            merged["activityType"] = type_dto
    start = activity_start(merged)
    if start is None:
        return None

    def f(*keys: str) -> float | None:
        return num(first(merged, *keys))

    avg_hr = f("averageHR", "averageHr", "avgHr")
    max_hr = f("maxHR", "maxHr")
    return ParsedActivity(
        start_time=start,
        sport=activity_sport(merged),
        duration_s=f("duration", "elapsedDuration", "movingDuration"),
        distance_m=f("distance"),
        avg_hr=round(avg_hr) if avg_hr else None,
        max_hr=round(max_hr) if max_hr else None,
        avg_speed=f("averageSpeed", "avgSpeed"),
        elev_gain_m=f("elevationGain", "totalAscent"),
        training_load=f("activityTrainingLoad", "trainingLoad"),
        aerobic_te=f("aerobicTrainingEffect", "trainingEffect"),
        anaerobic_te=f("anaerobicTrainingEffect"),
        hr_zone_s=_zone_times(merged),
        raw=trim_raw({"summary": summary, **({"details": details} if details else {})}),
        external_id=activity_id(merged),
    )


def iter_days(start: date, end: date) -> Iterable[date]:
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def raw_by_day(data: Any, *wrappers: str) -> dict[date, Any]:
    """Per-day trimmed raw records of a range endpoint (kept in `daily_metrics.raw`)."""
    out: dict[date, Any] = {}
    for record in _records(data, *wrappers):
        day = _day_of(
            record, "generic.calendarDate", "running.calendarDate", "cycling.calendarDate"
        )
        if day is not None:
            out[day] = trim_raw(record)
    return out
