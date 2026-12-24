"""TCX (Garmin Training Center XML) via defusedxml + ElementTree."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from xml.etree.ElementTree import Element

from app.ingest.activities import ParsedActivity, as_utc
from app.ingest.errors import IngestError
from app.ingest.xml_safety import local, safe_xml


def _child(element: Element, name: str) -> Element | None:
    for child in element:
        if local(str(child.tag)) == name:
            return child
    return None


def _children(element: Element, name: str) -> list[Element]:
    return [child for child in element if local(str(child.tag)) == name]


def _text(element: Element | None, *path: str) -> str | None:
    node = element
    for name in path:
        if node is None:
            return None
        node = _child(node, name)
    return node.text.strip() if node is not None and node.text else None


def _float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return as_utc(datetime.fromisoformat(value))
    except ValueError:
        return None


def parse_tcx(data: bytes) -> ParsedActivity:
    root = safe_xml(data)
    activities = next((el for el in root.iter() if local(str(el.tag)) == "Activities"), None)
    activity = _child(activities, "Activity") if activities is not None else None
    if activity is None:
        raise IngestError("TCX has no activity")

    laps: list[dict[str, Any]] = []
    hr_samples: list[tuple[float, int]] = []
    times: list[datetime] = []
    alt_prev: float | None = None
    ascent = 0.0
    total_time = 0.0
    total_distance = 0.0
    max_hr: int | None = None
    for index, lap in enumerate(_children(activity, "Lap"), start=1):
        lap_time = _float(_text(lap, "TotalTimeSeconds"))
        lap_distance = _float(_text(lap, "DistanceMeters"))
        lap_avg = _float(_text(lap, "AverageHeartRateBpm", "Value"))
        lap_max = _float(_text(lap, "MaximumHeartRateBpm", "Value"))
        start = _time(lap.get("StartTime"))
        total_time += lap_time or 0.0
        total_distance += lap_distance or 0.0
        if lap_max is not None:
            max_hr = max(max_hr or 0, round(lap_max))
        laps.append(
            {
                "index": index,
                "start_time": start.isoformat() if start else None,
                "duration_s": lap_time,
                "distance_m": lap_distance,
                "avg_hr": round(lap_avg) if lap_avg is not None else None,
                "max_hr": round(lap_max) if lap_max is not None else None,
                "avg_speed": (lap_distance / lap_time) if lap_distance and lap_time else None,
            }
        )
        for point in (el for el in lap.iter() if local(str(el.tag)) == "Trackpoint"):
            ts = _time(_text(point, "Time"))
            if ts is None:
                continue
            times.append(ts)
            hr = _float(_text(point, "HeartRateBpm", "Value"))
            if hr is not None and 0 < hr < 255:
                hr_samples.append((ts.timestamp(), round(hr)))
            alt = _float(_text(point, "AltitudeMeters"))
            if alt is not None:
                if alt_prev is not None and alt > alt_prev:
                    ascent += alt - alt_prev
                alt_prev = alt

    start_time = _time(_text(activity, "Id")) or (min(times) if times else None)
    if start_time is None:
        raise IngestError("TCX has no start time")
    if not total_time and len(times) >= 2:
        total_time = (max(times) - min(times)).total_seconds()
    hrs = [bpm for _t, bpm in hr_samples]
    if max_hr is None and hrs:
        max_hr = max(hrs)
    return ParsedActivity(
        start_time=start_time,
        sport=activity.get("Sport"),
        duration_s=total_time or None,
        distance_m=total_distance or None,
        avg_hr=round(sum(hrs) / len(hrs)) if hrs else None,
        max_hr=max_hr,
        avg_speed=(total_distance / total_time) if total_distance and total_time else None,
        elev_gain_m=round(ascent, 1) if ascent else None,
        laps=laps or None,
        raw={"format": "tcx", "points": len(times)},
        hr_samples=hr_samples,
    )
