"""Garmin Connect "Activities.csv" export (Connect web -> Activities -> Export CSV).

Assumed format (EN UI, metric units): headers `Activity Type`, `Date`
(`YYYY-MM-DD HH:MM:SS`, local time), `Title`, `Distance` (km; pool swims in m),
`Time` (`HH:MM:SS[.f]`), `Avg HR`, `Max HR`, `Aerobic TE`, `Total Ascent`,
`Training Stress Score®`; `--` means empty; numbers may use `,` as a thousands
separator. Any other CSV is rejected.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import datetime, tzinfo
from typing import Any

from app.ingest.activities import ParsedActivity, normalize_sport
from app.ingest.errors import UnsupportedFile

MAX_ROWS = 20_000

# canonical name -> accepted header spellings (lowercase)
_HEADERS: dict[str, tuple[str, ...]] = {
    "type": ("activity type",),
    "date": ("date",),
    "title": ("title",),
    "distance": ("distance",),
    "time": ("time", "elapsed time", "moving time"),
    "avg_hr": ("avg hr", "average hr"),
    "max_hr": ("max hr", "maximum hr"),
    "aerobic_te": ("aerobic te",),
    "ascent": ("total ascent", "elev gain"),
    "load": ("training stress score®", "training stress score", "training load"),
}
_REQUIRED = ("type", "date", "time")
_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%m/%d/%Y %H:%M", "%d.%m.%Y %H:%M")


def _column_map(header: list[str]) -> dict[str, int]:
    lowered = [cell.strip().lower() for cell in header]
    found: dict[str, int] = {}
    for name, spellings in _HEADERS.items():
        for spelling in spellings:
            if spelling in lowered:
                found[name] = lowered.index(spelling)
                break
    return found


def _number(value: str | None) -> float | None:
    if value is None:
        return None
    cleaned = value.strip().replace(",", "")
    if not cleaned or cleaned in {"--", "-"}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _duration(value: str | None) -> float | None:
    if value is None:
        return None
    match = re.fullmatch(r"\s*(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)\s*", value)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + float(seconds)


def _date(value: str, tz: tzinfo) -> datetime | None:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value.strip(), fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def is_garmin_csv(data: bytes) -> bool:
    try:
        header = next(csv.reader(io.StringIO(data[:8192].decode("utf-8-sig", errors="replace"))))
    except StopIteration:
        return False
    return all(name in _column_map(header) for name in _REQUIRED)


def parse_csv(data: bytes, tz: tzinfo) -> list[ParsedActivity]:
    """One `ParsedActivity` per row. `tz`: the user's timezone (dates in the export are local)."""
    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise UnsupportedFile("empty CSV") from None
    columns = _column_map(header)
    if any(name not in columns for name in _REQUIRED):
        raise UnsupportedFile("only the Garmin Connect activities CSV export is supported")

    def cell(row: list[str], name: str) -> str | None:
        index = columns.get(name)
        return row[index] if index is not None and index < len(row) else None

    out: list[ParsedActivity] = []
    for row_number, row in enumerate(reader, start=1):
        if row_number > MAX_ROWS:
            break
        raw_date = cell(row, "date")
        start = _date(raw_date, tz) if raw_date else None
        if start is None:
            continue
        sport_raw = (cell(row, "type") or "").strip() or None
        sport = normalize_sport(sport_raw)
        distance = _number(cell(row, "distance"))
        if distance is not None:
            # Distance is km, except pool swims which Garmin exports in metres.
            distance = distance if sport == "swimming" and distance >= 100 else distance * 1000
        duration = _duration(cell(row, "time"))
        avg_hr = _number(cell(row, "avg_hr"))
        max_hr = _number(cell(row, "max_hr"))
        identity = f"{start.isoformat()}|{sport_raw}|{cell(row, 'title') or ''}"
        raw: dict[str, Any] = {"format": "csv", "activity_type": sport_raw}
        out.append(
            ParsedActivity(
                start_time=start,
                sport=sport_raw,
                duration_s=duration,
                distance_m=distance,
                avg_hr=round(avg_hr) if avg_hr else None,
                max_hr=round(max_hr) if max_hr else None,
                avg_speed=(distance / duration) if distance and duration else None,
                elev_gain_m=_number(cell(row, "ascent")),
                training_load=_number(cell(row, "load")),
                aerobic_te=_number(cell(row, "aerobic_te")),
                raw=raw,
                external_id="csv-" + hashlib.sha256(identity.encode()).hexdigest()[:56],
            )
        )
    return out
