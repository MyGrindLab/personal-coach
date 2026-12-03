"""FIT/GPX/TCX/CSV parsers, the zip walker and its zip-bomb guard, sport normalization."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.ingest.activities import normalize_sport, zone_seconds
from app.ingest.csv_ import is_garmin_csv, parse_csv
from app.ingest.errors import ArchiveLimitExceeded, IngestError, UnsupportedFile
from app.ingest.fit import parse_fit
from app.ingest.gpx import parse_gpx
from app.ingest.tcx import parse_tcx
from app.ingest.zip_ import ZipLimits, iter_activity_files
from tests.fitgen import build_fit

FILES = Path(__file__).parent.parent / "fixtures" / "files"
START = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)


def zip_bytes(entries: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


# --- FIT ------------------------------------------------------------------------------


def test_fit_session_laps_and_samples() -> None:
    parsed = parse_fit(build_fit(START, heart_rates=(120, 140, 160), laps=3))
    assert parsed.start_time == START
    assert parsed.sport == "running"
    assert parsed.duration_s == 1800
    assert parsed.distance_m == 5000
    assert (parsed.avg_hr, parsed.max_hr) == (140, 160)
    assert parsed.elev_gain_m == 42
    assert parsed.aerobic_te == pytest.approx(3.2)
    assert parsed.laps is not None
    assert [lap["index"] for lap in parsed.laps] == [1, 2, 3]
    assert len(parsed.hr_samples) == 3


def test_fit_without_session_falls_back_to_records() -> None:
    parsed = parse_fit(build_fit(START, include_session=False, heart_rates=(100, 150)))
    assert parsed.start_time == START
    assert parsed.duration_s == 1800
    assert parsed.distance_m == 5000
    assert parsed.max_hr == 150


@pytest.mark.parametrize("data", [b"", b"not a fit file at all", build_fit(START)[:20]])
def test_fit_rejects_garbage(data: bytes) -> None:
    with pytest.raises(IngestError):
        parse_fit(data)


# --- GPX / TCX ------------------------------------------------------------------------


def test_gpx() -> None:
    parsed = parse_gpx((FILES / "run.gpx").read_bytes())
    assert parsed.start_time == datetime(2026, 11, 28, 7, 0, tzinfo=UTC)
    assert parsed.sport == "running"
    assert parsed.duration_s == 300
    assert parsed.distance_m is not None
    assert 950 < parsed.distance_m < 1050
    assert (parsed.avg_hr, parsed.max_hr) == (140, 160)
    assert parsed.elev_gain_m is not None


def test_tcx() -> None:
    parsed = parse_tcx((FILES / "ride.tcx").read_bytes())
    assert parsed.start_time == datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    assert parsed.sport == "cycling"
    assert parsed.duration_s == 1200
    assert parsed.distance_m == 10500
    assert parsed.max_hr == 165
    assert parsed.elev_gain_m == 35  # +20, -5, +15
    assert parsed.laps is not None
    assert len(parsed.laps) == 2
    assert parsed.laps[1]["avg_hr"] == 145


BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;">]>
<gpx><trk><name>&lol2;</name></trk></gpx>"""


@pytest.mark.parametrize("parser", [parse_gpx, parse_tcx])
def test_xml_with_dtd_entities_is_rejected(parser: object) -> None:
    with pytest.raises(IngestError):
        parser(BILLION_LAUGHS)  # type: ignore[operator]


@pytest.mark.parametrize("parser", [parse_gpx, parse_tcx])
def test_malformed_xml_is_rejected(parser: object) -> None:
    with pytest.raises(IngestError):
        parser(b"<gpx><trk>")  # type: ignore[operator]


# --- CSV ------------------------------------------------------------------------------


def test_garmin_csv_rows() -> None:
    data = (FILES / "activities.csv").read_bytes()
    assert is_garmin_csv(data)
    rows = parse_csv(data, ZoneInfo("Europe/Berlin"))
    assert [row.sport for row in rows] == ["running", "swimming", "strength"]
    run, swim, gym = rows
    assert run.start_time == datetime(2026, 11, 20, 6, 30, tzinfo=UTC)  # local CET -> UTC
    assert run.distance_m == pytest.approx(8020)
    assert run.duration_s == 2710
    assert (run.avg_hr, run.max_hr) == (142, 158)
    assert run.training_load is None  # "--"
    assert swim.distance_m == 1500  # pool swims are exported in metres
    assert swim.duration_s == pytest.approx(2100.5)
    assert gym.distance_m == 0
    assert run.external_id is not None
    assert run.external_id.startswith("csv-")
    assert len({row.external_id for row in rows}) == 3
    # Re-parsing yields the same ids (re-import dedupes).
    assert [r.external_id for r in parse_csv(data, ZoneInfo("Europe/Berlin"))] == [
        r.external_id for r in rows
    ]


def test_other_csv_is_rejected() -> None:
    data = b"name,value\nfoo,1\n"
    assert not is_garmin_csv(data)
    with pytest.raises(UnsupportedFile):
        parse_csv(data, ZoneInfo("UTC"))


# --- ZIP ------------------------------------------------------------------------------


def test_zip_with_nested_garmin_export_layout() -> None:
    fit_a = build_fit(START)
    fit_b = build_fit(START.replace(day=29), sport="cycling")
    inner = zip_bytes({"a_ACTIVITY.fit": fit_a, "b_ACTIVITY.fit": fit_b, "notes.txt": b"x"})
    outer = zip_bytes(
        {
            "DI_CONNECT/DI-Connect-Fitness/summarizedActivities.json": b"[]",
            "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip": inner,
            "run.gpx": (FILES / "run.gpx").read_bytes(),
            "__MACOSX/._run.gpx": b"junk",
        }
    )
    members = list(iter_activity_files(io.BytesIO(outer)))
    assert sorted(m.name for m in members) == ["a_ACTIVITY.fit", "b_ACTIVITY.fit", "run.gpx"]
    assert {m.data for m in members} >= {fit_a, fit_b}


def test_zip_bomb_ratio_guard() -> None:
    bomb = zip_bytes({"huge.fit": b"\0" * (5 * 1024 * 1024)})
    with pytest.raises(ArchiveLimitExceeded):
        list(iter_activity_files(io.BytesIO(bomb)))


def test_zip_entry_count_limit() -> None:
    archive = zip_bytes({f"f{i}.gpx": b"<gpx/>" for i in range(11)})
    with pytest.raises(ArchiveLimitExceeded):
        list(iter_activity_files(io.BytesIO(archive), ZipLimits(max_entries=10)))


def test_zip_total_size_limit_counts_nested_bytes() -> None:
    payload = bytes(range(256)) * 400  # ~100 KB, incompressible enough
    inner = zip_bytes({"a.fit": payload, "b.fit": payload}, zipfile.ZIP_STORED)
    outer = zip_bytes({"inner.zip": inner}, zipfile.ZIP_STORED)
    with pytest.raises(ArchiveLimitExceeded):
        list(iter_activity_files(io.BytesIO(outer), ZipLimits(max_total_bytes=250_000)))


def test_zip_nesting_depth_limit() -> None:
    data = zip_bytes({"a.gpx": b"<gpx/>"})
    for _ in range(3):
        data = zip_bytes({"n.zip": data}, zipfile.ZIP_STORED)
    with pytest.raises(ArchiveLimitExceeded):
        list(iter_activity_files(io.BytesIO(data), ZipLimits(max_depth=2)))


def test_corrupt_outer_zip_and_skipped_nested_zip() -> None:
    with pytest.raises(IngestError):
        list(iter_activity_files(io.BytesIO(b"PK\x03\x04 nope")))
    skipped: list[str] = []
    outer = zip_bytes({"broken.zip": b"not a zip", "ok.gpx": b"<gpx/>"})
    members = list(iter_activity_files(io.BytesIO(outer), skipped=skipped))
    assert [m.name for m in members] == ["ok.gpx"]
    assert skipped == ["broken.zip"]


# --- helpers --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "family"),
    [
        ("running", "running"),
        ("trail_running", "running"),
        ("Treadmill Running", "running"),
        ("road_biking", "cycling"),
        ("Biking", "cycling"),
        ("lap_swimming", "swimming"),
        ("Pool Swim", "swimming"),
        ("strength_training", "strength"),
        ("Бег", "running"),
        ("indoor_rowing", "rowing"),
        ("", None),
        (None, None),
        ("Paddleboarding", "paddleboarding"),
    ],
)
def test_normalize_sport(raw: str | None, family: str | None) -> None:
    assert normalize_sport(raw) == family


def test_zone_seconds() -> None:
    zones = [
        {"zone": i, "min": floor, "max": 0} for i, floor in enumerate((100, 120, 140, 160, 180), 1)
    ]
    samples = [(0.0, 90), (10.0, 110), (20.0, 130), (30.0, 150), (40.0, 190), (100.0, 170)]
    # 90 is below zone 1 (ignored); the 60 s gap after 190 is capped at 30 s.
    assert zone_seconds(samples, zones) == [10.0, 10.0, 10.0, 0.0, 30.0]
    assert zone_seconds(samples, None) is None
    assert zone_seconds(samples, zones[:3]) is None
