"""GPX tracks (gpxpy, after a defusedxml safety pass): duration, distance, elevation, HR."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import gpxpy
import gpxpy.gpx

from app.ingest.activities import ParsedActivity, as_utc
from app.ingest.errors import IngestError
from app.ingest.xml_safety import local, safe_xml


def _hr_from_extensions(point: Any) -> int | None:
    """Garmin `gpxtpx:TrackPointExtension/gpxtpx:hr` (any namespace prefix)."""
    for ext in getattr(point, "extensions", None) or []:
        for element in ext.iter():
            if local(str(element.tag)) == "hr" and element.text:
                try:
                    return round(float(element.text))
                except ValueError:
                    return None
    return None


def parse_gpx(data: bytes) -> ParsedActivity:
    safe_xml(data)  # rejects DTD/entity tricks before gpxpy (stdlib parser) sees the bytes
    try:
        gpx = gpxpy.parse(data.decode("utf-8-sig", errors="replace"))
    except (gpxpy.gpx.GPXException, ValueError) as exc:
        raise IngestError("malformed GPX") from exc

    times: list[datetime] = []
    hr_samples: list[tuple[float, int]] = []
    sport: str | None = None
    for track in gpx.tracks:
        sport = sport or (track.type or None)
        for segment in track.segments:
            for point in segment.points:
                if point.time is None:
                    continue
                ts = as_utc(point.time)
                times.append(ts)
                hr = _hr_from_extensions(point)
                if hr is not None and 0 < hr < 255:
                    hr_samples.append((ts.timestamp(), hr))
    if not times:
        raise IngestError("GPX has no timed track points")
    start, end = min(times), max(times)
    distance = gpx.length_3d() or gpx.length_2d() or None
    uphill = gpx.get_uphill_downhill().uphill
    duration = (end - start).total_seconds()
    hrs = [bpm for _t, bpm in hr_samples]
    return ParsedActivity(
        start_time=start,
        sport=sport,
        duration_s=duration or None,
        distance_m=float(distance) if distance else None,
        avg_hr=round(sum(hrs) / len(hrs)) if hrs else None,
        max_hr=max(hrs) if hrs else None,
        avg_speed=(float(distance) / duration) if distance and duration else None,
        elev_gain_m=float(uphill) if uphill else None,
        raw={"format": "gpx", "points": len(times)},
        hr_samples=hr_samples,
    )
