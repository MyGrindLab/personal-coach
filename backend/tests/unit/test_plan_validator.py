"""Plan hard filter (design 5.6): every constraint kind, rules merging, replacement."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from app.db.models import ConstraintKind, ConstraintSource, HealthConstraint
from app.domain.health.constraints import (
    ConstraintProposal,
    Rules,
    parse_available_days,
    rules_from,
)
from app.domain.plans.schema import Plan, Session, normalize_exercise_key
from app.domain.plans.validate import (
    check_session,
    enforce_plan,
    enforce_sessions,
    safe_replacement,
    violations_prompt,
)

MONDAY = dt.date(2026, 12, 7)


def make_session(
    *,
    day: dt.date = MONDAY,
    sport: str = "running",
    type_: str = "easy",
    minutes: int = 45,
    zone: int | None = 2,
    rpe: int | None = 4,
    exercises: list[dict[str, Any]] | None = None,
) -> Session:
    return Session.model_validate(
        {
            "date": day.isoformat(),
            "sport": sport,
            "type": type_,
            "title": "Session",
            "duration_min": minutes,
            "intensity": {"hr_zone": zone, "pace_min_km": None, "rpe": rpe},
            "blocks": [
                {
                    "kind": "main",
                    "description": "main set",
                    "repeats": None,
                    "exercises": exercises or [],
                }
            ],
            "why": "aerobic base",
        }
    )


def exercise(key: str, tags: list[str]) -> dict[str, Any]:
    return {
        "exercise_key": key,
        "name": key,
        "sets": 3,
        "reps": 10,
        "duration_s": None,
        "rest_s": 60,
        "load_hint": None,
        "tags": tags,
    }


def constraint(
    kind: ConstraintKind, value: dict[str, Any], active: bool = True
) -> HealthConstraint:
    return HealthConstraint(
        user_id=1, kind=kind, value=value, source=ConstraintSource.MANUAL, active=active
    )


def codes(session: Session, rules: Rules) -> set[str]:
    return {v.code for v in check_session(session, rules)}


def test_no_rules_no_violations() -> None:
    assert check_session(make_session(zone=5, rpe=10, minutes=300), Rules()) == []


def test_max_hr_zone() -> None:
    rules = rules_from([constraint(ConstraintKind.MAX_HR_ZONE, {"zone": 2})])
    assert codes(make_session(zone=3), rules) == {"zone"}
    assert codes(make_session(zone=2), rules) == set()
    # A hard type with no explicit zone can't prove it respects the cap.
    assert codes(make_session(type_="interval", zone=None), rules) == {"zone"}


def test_max_hr_bpm_uses_zone_bounds_or_is_conservative() -> None:
    zones = [{"zone": z, "min": 100 + 15 * z, "max": 115 + 15 * z} for z in range(1, 6)]
    rules = rules_from([constraint(ConstraintKind.MAX_HR_BPM, {"bpm": 150})], hr_zones=zones)
    # zone upper bounds: 130, 145, 160, ... → zone 2 is the highest that fits under 150
    assert rules.effective_max_zone == 2
    assert codes(make_session(zone=3), rules) == {"zone"}
    no_zones = rules_from([constraint(ConstraintKind.MAX_HR_BPM, {"bpm": 170})])
    assert no_zones.effective_max_zone == 2


def test_max_rpe() -> None:
    rules = rules_from([constraint(ConstraintKind.MAX_RPE, {"rpe": 5})])
    assert codes(make_session(rpe=7), rules) == {"rpe"}
    assert codes(make_session(rpe=5), rules) == set()


def test_max_session_min() -> None:
    rules = rules_from([constraint(ConstraintKind.MAX_SESSION_MIN, {"minutes": 30})])
    assert codes(make_session(minutes=45), rules) == {"duration"}


def test_no_impact_bans_running_and_jumping() -> None:
    rules = rules_from([constraint(ConstraintKind.NO_IMPACT, {})])
    assert codes(make_session(sport="running"), rules) == {"impact_sport"}
    assert codes(make_session(sport="бег"), rules) == {"impact_sport"}
    jumps = make_session(
        sport="strength", type_="strength", exercises=[exercise("box_jump", ["jumping"])]
    )
    assert codes(jumps, rules) == {"tag"}
    assert codes(make_session(sport="cycling"), rules) == set()


def test_avoid_tag_and_exercise() -> None:
    rules = rules_from(
        [
            constraint(ConstraintKind.AVOID_TAG, {"tag": "spinal_load"}),
            constraint(ConstraintKind.AVOID_EXERCISE, {"exercise_key": "Back Squat"}),
        ]
    )
    session = make_session(
        sport="strength",
        type_="strength",
        exercises=[exercise("deadlift", ["spinal_load"]), exercise("back_squat", [])],
    )
    assert codes(session, rules) == {"tag", "exercise"}


def test_no_training_and_hold_flag_everything_but_rest() -> None:
    no_training = rules_from([constraint(ConstraintKind.NO_TRAINING, {})])
    assert codes(make_session(type_="mobility", sport="mobility"), no_training) == {"no_training"}
    assert codes(make_session(type_="rest", sport="rest"), no_training) == set()
    hold = rules_from([], hold=True)
    assert "hold" in codes(make_session(), hold)


def test_unavailable_day() -> None:
    rules = rules_from([], available_days=frozenset({1, 3}))  # Tue, Thu
    assert codes(make_session(day=MONDAY), rules) == {"day"}
    assert codes(make_session(day=MONDAY + dt.timedelta(days=1)), rules) == set()


def test_inactive_constraints_are_ignored_and_strictest_wins() -> None:
    rules = rules_from(
        [
            constraint(ConstraintKind.MAX_HR_ZONE, {"zone": 1}, active=False),
            constraint(ConstraintKind.MAX_HR_ZONE, {"zone": 4}),
            constraint(ConstraintKind.MAX_HR_ZONE, {"zone": 3}),
        ]
    )
    assert rules.max_zone == 3


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (["mon", "Wednesday", "пт"], frozenset({0, 2, 4})),
        ([1, 7], frozenset({0, 6})),
        ([], None),
        (None, None),
        (["xyz"], None),
    ],
)
def test_parse_available_days(raw: Any, expected: frozenset[int] | None) -> None:
    assert parse_available_days(raw) == expected


def test_replacement_is_mobility_or_rest_and_names_the_constraint() -> None:
    rules = rules_from([constraint(ConstraintKind.MAX_HR_ZONE, {"zone": 2})])
    bad = make_session(type_="interval", zone=4, rpe=8)
    replaced = safe_replacement(bad, check_session(bad, rules), rules, "en")
    assert replaced.type == "mobility"
    assert replaced.date == bad.date
    assert "zone 2" in replaced.why
    assert check_session(replaced, rules) == []

    blocked = rules_from([constraint(ConstraintKind.NO_TRAINING, {})])
    rest = safe_replacement(bad, check_session(bad, blocked), blocked, "ru")
    assert rest.type == "rest"
    assert "Заменено" in rest.why


def test_replacement_respects_duration_and_rpe_caps() -> None:
    rules = rules_from(
        [
            constraint(ConstraintKind.MAX_SESSION_MIN, {"minutes": 10}),
            constraint(ConstraintKind.MAX_RPE, {"rpe": 1}),
        ]
    )
    bad = make_session(minutes=60)
    replaced = safe_replacement(bad, check_session(bad, rules), rules, "en")
    assert replaced.duration_min == 10
    assert replaced.intensity.rpe == 1
    assert check_session(replaced, rules) == []


def test_enforce_plan_replaces_only_violations() -> None:
    rules = rules_from([constraint(ConstraintKind.MAX_RPE, {"rpe": 6})])
    plan = Plan.model_validate(
        {
            "title": "Base",
            "rationale": "r",
            "phases": [{"name": "Base", "weeks": 4, "focus": "aerobic"}],
            "weeks": [
                {
                    "index": 1,
                    "start_date": MONDAY.isoformat(),
                    "focus": "f",
                    "sessions": [
                        make_session(rpe=4).model_dump(mode="json", by_alias=True),
                        make_session(rpe=9, type_="interval").model_dump(
                            mode="json", by_alias=True
                        ),
                    ],
                }
            ],
        }
    )
    fixed, replaced = enforce_plan(plan, rules, "en")
    assert replaced == 1
    assert [s.type for s in fixed.sessions()] == ["easy", "mobility"]
    assert all(check_session(s, rules) == [] for s in fixed.sessions())


def test_violations_prompt_lists_each_session() -> None:
    rules = rules_from([constraint(ConstraintKind.MAX_RPE, {"rpe": 3})])
    sessions = [make_session(rpe=5), make_session(rpe=2)]
    found = {0: check_session(sessions[0], rules)}
    prompt = violations_prompt(sessions, found)
    assert "rpe: 5 (limit: 3)" in prompt
    assert MONDAY.isoformat() in prompt
    _, count = enforce_sessions(sessions, rules, "en")
    assert count == 1


def test_proposal_values() -> None:
    def proposal(kind: str, **kw: Any) -> ConstraintProposal:
        base: dict[str, Any] = dict.fromkeys(
            ("zone", "bpm", "rpe", "minutes", "tag", "exercise_key")
        )
        return ConstraintProposal.model_validate({**base, **kw, "kind": kind, "description": "d"})

    assert proposal("max_hr_zone", zone=2).to_value() == {"zone": 2}
    assert proposal("max_hr_zone", zone=9).to_value() is None
    assert proposal("max_hr_zone").to_value() is None
    assert proposal("avoid_exercise", exercise_key="Back Squat!").to_value() == {
        "exercise_key": "back_squat"
    }
    assert proposal("no_impact").to_value() == {}


def test_exercise_key_slug() -> None:
    assert normalize_exercise_key("Romanian Deadlift (RDL)") == "romanian_deadlift_rdl"
    assert len(normalize_exercise_key("x" * 80)) == 40
    assert normalize_exercise_key("приседания") == "exercise"


def test_pace_alias_round_trip() -> None:
    raw = make_session().model_dump(mode="json", by_alias=True)
    raw["intensity"]["pace_min_km"] = {"from": 5.5, "to": 6.0}
    session = Session.model_validate(raw)
    assert session.intensity.pace_min_km is not None
    assert session.intensity.pace_min_km.from_ == 5.5
    assert session.to_payload()["intensity"]["pace_min_km"] == {"from": 5.5, "to": 6.0}  # type: ignore[index]
