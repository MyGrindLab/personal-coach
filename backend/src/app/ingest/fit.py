"""FIT activity files (fitdecode): session -> summary, lap -> laps, record -> HR samples."""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any

import fitdecode

from app.ingest.activities import ParsedActivity, as_utc
from app.ingest.errors import IngestError


def is_fit(data: bytes) -> bool:
    return len(data) >= 12 and data[8:12] == b".FIT"


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _int(value: Any) -> int | None:
    number = _num(value)
    return round(number) if number is not None else None


def _fields(frame: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for fld in frame.fields:
        if fld.name and fld.value is not None and fld.name not in out:
            out[fld.name] = fld.value
    return out


def _speed(values: dict[str, Any]) -> float | None:
    return _num(values.get("enhanced_avg_speed")) or _num(values.get("avg_speed"))


def _lap(index: int, values: dict[str, Any]) -> dict[str, Any]:
    start = values.get("start_time")
    return {
        "index": index,
        "start_time": as_utc(start).isoformat() if isinstance(start, datetime) else None,
        "duration_s": _num(values.get("total_timer_time"))
        or _num(values.get("total_elapsed_time")),
        "distance_m": _num(values.get("total_distance")),
        "avg_hr": _int(values.get("avg_heart_rate")),
        "max_hr": _int(values.get("max_heart_rate")),
        "avg_speed": _speed(values),
    }


def parse_fit(data: bytes) -> ParsedActivity:
    """Parse one FIT activity. Raises `IngestError` when it isn't a usable activity file."""
    if not is_fit(data):
        raise IngestError("not a FIT file")
    sessions: list[dict[str, Any]] = []
    laps: list[dict[str, Any]] = []
    hr_samples: list[tuple[float, int]] = []
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    last_distance: float | None = None
    try:
        with fitdecode.FitReader(
            io.BytesIO(data), check_crc=fitdecode.CrcCheck.WARN, keep_raw_chunks=False
        ) as reader:
            for frame in reader:
                if not isinstance(frame, fitdecode.FitDataMessage):
                    continue
                if frame.name == "session":
                    sessions.append(_fields(frame))
                elif frame.name == "lap":
                    laps.append(_lap(len(laps) + 1, _fields(frame)))
                elif frame.name == "record":
                    values = _fields(frame)
                    ts = values.get("timestamp")
                    if not isinstance(ts, datetime):
                        continue
                    ts = as_utc(ts)
                    first_ts = first_ts or ts
                    last_ts = ts
                    hr = _int(values.get("heart_rate"))
                    if hr is not None and 0 < hr < 255:
                        hr_samples.append((ts.timestamp(), hr))
                    distance = _num(values.get("distance"))
                    if distance is not None:
                        last_distance = distance
    except (fitdecode.FitError, ValueError, KeyError, IndexError, EOFError) as exc:
        raise IngestError("corrupt FIT file") from exc

    session = sessions[0] if sessions else {}
    start = session.get("start_time")
    start_time = as_utc(start) if isinstance(start, datetime) else first_ts
    if start_time is None:
        raise IngestError("FIT file has no session or records (not an activity?)")
    sport = session.get("sport")
    hrs = [bpm for _t, bpm in hr_samples]
    duration = _num(session.get("total_timer_time")) or _num(session.get("total_elapsed_time"))
    if duration is None and first_ts is not None and last_ts is not None:
        duration = (last_ts - first_ts).total_seconds()
    raw = {
        key: (value.isoformat() if isinstance(value, datetime) else value)
        for key, value in session.items()
        if isinstance(value, str | int | float | datetime) and not isinstance(value, bool)
    }
    return ParsedActivity(
        start_time=start_time,
        sport=str(sport) if sport is not None else None,
        duration_s=duration,
        distance_m=_num(session.get("total_distance")) or last_distance,
        avg_hr=_int(session.get("avg_heart_rate")) or (round(sum(hrs) / len(hrs)) if hrs else None),
        max_hr=_int(session.get("max_heart_rate")) or (max(hrs) if hrs else None),
        avg_speed=_speed(session),
        elev_gain_m=_num(session.get("total_ascent")),
        training_load=_num(session.get("training_load_peak")),
        aerobic_te=_num(session.get("total_training_effect")),
        anaerobic_te=_num(session.get("total_anaerobic_training_effect")),
        laps=laps or None,
        raw={"fit_session": raw} if raw else None,
        hr_samples=hr_samples,
    )
