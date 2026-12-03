"""Defensive mapping of (hand-written, see fixtures/garmin/README.md) Garmin responses."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from app.garmin import mapping

FIXTURES = Path(__file__).parent.parent / "fixtures" / "garmin"


def load(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def test_sleep() -> None:
    assert mapping.map_sleep(load("sleep")) == {
        "sleep_s": 27000,
        "sleep_score": 82,
        "spo2_avg": 95.0,
        "resting_hr": 48,
        "hrv_avg": 61.0,
    }


def test_hrv() -> None:
    assert mapping.map_hrv(load("hrv")) == {"hrv_avg": 63.0, "hrv_status": "BALANCED"}


def test_body_battery_from_both_sample_shapes() -> None:
    assert mapping.map_body_battery(load("body_battery")) == {
        date(2026, 11, 29): {"bb_max": 88, "bb_min": 22},
        date(2026, 11, 30): {"bb_max": 92, "bb_min": 25},
    }


def test_daily_summaries() -> None:
    rows = mapping.map_daily_summaries(load("daily_summaries"))
    assert rows[date(2026, 11, 29)] == {"steps": 10234, "resting_hr": 50, "stress_avg": 31}
    assert rows[date(2026, 11, 30)] == {"steps": 4321, "resting_hr": 47}


def test_stress_ignores_negative_no_data_values() -> None:
    assert mapping.map_stress(load("stress")) == {
        date(2026, 11, 29): {"stress_avg": 33},
        date(2026, 11, 30): {},
    }


def test_vo2max_prefers_generic() -> None:
    assert mapping.map_vo2max(load("vo2max")) == {date(2026, 11, 29): {"vo2max": 51.4}}


def test_hr_zones_prefers_default_sport() -> None:
    result = mapping.map_hr_zones(load("hr_zones"))
    assert result is not None
    assert result["max_hr"] == 190
    assert result["resting_hr"] == 48
    assert result["lthr"] == 168
    assert result["hr_zones"][0] == {"zone": 1, "min": 119, "max": 132}
    assert result["hr_zones"][4] == {"zone": 5, "min": 176, "max": 190}


def test_activity_summary_plus_details() -> None:
    summary, other = load("activities_search")
    parsed = mapping.map_activity(summary, load("activity_details"))
    assert parsed is not None
    assert parsed.external_id == "17001"
    assert parsed.start_time == datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
    assert parsed.sport == "running"
    assert parsed.duration_s == 1800.5
    assert parsed.distance_m == 5012.3
    assert (parsed.avg_hr, parsed.max_hr) == (150, 172)
    assert parsed.training_load == 95.3
    assert parsed.hr_zone_s == [60.0, 600.0, 900.0, 240.0, 0.0]
    assert parsed.raw is not None
    assert "details" in parsed.raw

    strength = mapping.map_activity(other)
    assert strength is not None
    assert strength.sport == "strength"
    assert strength.start_time == datetime(2026, 11, 28, 2, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "payload", [None, [], {}, "garbage", 42, [None, "x"], {"data": "nope"}, [{"calendarDate": 1}]]
)
def test_unexpected_shapes_map_to_nothing(payload: Any) -> None:
    assert mapping.map_sleep(payload) == {}
    assert mapping.map_hrv(payload) == {}
    assert mapping.map_body_battery(payload) == {}
    assert mapping.map_daily_summaries(payload) == {}
    assert mapping.map_stress(payload) == {}
    assert mapping.map_vo2max(payload) == {}
    assert mapping.map_hr_zones(payload) is None


def test_activity_without_start_is_skipped() -> None:
    assert mapping.map_activity({"activityId": 1}) is None


def test_trim_raw_cuts_long_arrays() -> None:
    assert mapping.trim_raw({"a": list(range(100)), "b": [1, 2]}) == {
        "a": {"_trimmed": 100},
        "b": [1, 2],
    }


def test_merge_rows_keeps_first_value() -> None:
    target: dict[date, dict[str, Any]] = {date(2026, 1, 1): {"resting_hr": 48}}
    mapping.merge_rows(target, {date(2026, 1, 1): {"resting_hr": 50, "steps": 10}})
    assert target == {date(2026, 1, 1): {"resting_hr": 48, "steps": 10}}
