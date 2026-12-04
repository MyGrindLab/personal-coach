"""Due-time rules for scheduled notifications: time zones, DST, thresholds (no DB)."""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime

import pytest

from app.db.models import Credential, CredentialStatus, JobKind, OnboardingState, Provider, User
from app.domain import notifications as notif
from app.llm.base import Msg, Purpose
from app.llm.e2e import canned_response
from app.llm.fake import FakeLLM


def user(
    tz: str = "UTC",
    *,
    morning: dt.time = dt.time(7, 0),
    weekly: dt.time = dt.time(19, 0),
    state: OnboardingState = OnboardingState.ACTIVE,
) -> User:
    return User(
        id=1,
        telegram_id=1,
        timezone=tz,
        morning_time=morning,
        weekly_summary_time=weekly,
        weekly_summary_enabled=True,
        onboarding_state=state,
        training_hold=False,
        bot_blocked_at=None,
    )


def garmin(expires: str | None, status: CredentialStatus = CredentialStatus.VALID) -> Credential:
    return Credential(
        user_id=1,
        provider=Provider.GARMIN,
        secret_enc="k",
        last4="0000",
        status=status,
        meta={"key_expires_at": expires} if expires else {},
    )


def at(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# --- morning ----------------------------------------------------------------------------


def test_morning_due_from_local_time_until_grace_ends() -> None:
    u = user("Europe/Berlin")  # UTC+1 in winter
    assert notif.morning_due(u, at(2026, 12, 7, 5, 59)) is None
    due = notif.morning_due(u, at(2026, 12, 7, 6, 0))
    assert due is not None
    assert due.job_kind is JobKind.MORNING
    assert due.key == "2026-12-07"
    assert due.payload == {"key": "2026-12-07"}
    assert notif.morning_due(u, at(2026, 12, 7, 8, 59)) is not None
    assert notif.morning_due(u, at(2026, 12, 7, 9, 0)) is None  # 3 h grace is over


def test_utc_plus_14_and_minus_10_get_their_own_local_dates() -> None:
    now = at(2026, 12, 7, 17, 30)
    kiritimati = notif.morning_due(user("Pacific/Kiritimati"), now)  # 07:30 on Dec 8
    honolulu = notif.morning_due(user("Pacific/Honolulu"), now)  # 07:30 on Dec 7
    assert kiritimati is not None
    assert kiritimati.key == "2026-12-08"
    assert honolulu is not None
    assert honolulu.key == "2026-12-07"
    # One minute before 07:00 local in each zone: nothing.
    assert notif.morning_due(user("Pacific/Kiritimati"), at(2026, 12, 7, 16, 59)) is None
    assert notif.morning_due(user("Pacific/Honolulu"), at(2026, 12, 7, 16, 59)) is None


def test_morning_due_follows_dst_shift() -> None:
    u = user("Europe/Berlin")
    # 2027-03-28: CET -> CEST. 07:00 local is 06:00 UTC the day before, 05:00 UTC that day.
    assert notif.morning_due(u, at(2027, 3, 27, 5, 59)) is None
    assert notif.morning_due(u, at(2027, 3, 27, 6, 0)) is not None
    assert notif.morning_due(u, at(2027, 3, 28, 4, 59)) is None
    assert notif.morning_due(u, at(2027, 3, 28, 5, 0)) is not None


def test_morning_time_inside_spring_forward_gap_fires_after_the_gap() -> None:
    # America/New_York 2027-03-14: 02:00 EST jumps to 03:00 EDT; 02:30 doesn't exist.
    u = user("America/New_York", morning=dt.time(2, 30))
    assert notif.morning_due(u, at(2027, 3, 14, 7, 29)) is None
    due = notif.morning_due(u, at(2027, 3, 14, 7, 30))  # 03:30 EDT
    assert due is not None
    assert due.key == "2027-03-14"


def test_repeated_fall_back_hour_keeps_one_key() -> None:
    # America/New_York 2027-11-07: 01:00-02:00 happens twice; first 01:30 is 05:30 UTC.
    u = user("America/New_York", morning=dt.time(1, 30))
    assert notif.morning_due(u, at(2027, 11, 7, 5, 29)) is None
    first = notif.morning_due(u, at(2027, 11, 7, 5, 30))
    second = notif.morning_due(u, at(2027, 11, 7, 6, 30))  # the second 01:30 (EST)
    assert first is not None
    assert second is not None
    assert first.key == second.key == "2027-11-07"


def test_unknown_time_zone_falls_back_to_utc() -> None:
    due = notif.morning_due(user("Not/AZone"), at(2026, 12, 7, 7, 0))
    assert due is not None
    assert due.key == "2026-12-07"


# --- weekly -----------------------------------------------------------------------------


def test_weekly_due_on_local_sunday_after_weekly_time() -> None:
    u = user("UTC")
    assert notif.weekly_due(u, at(2026, 12, 12, 20, 0)) is None  # Saturday
    assert notif.weekly_due(u, at(2026, 12, 13, 18, 59)) is None
    due = notif.weekly_due(u, at(2026, 12, 13, 19, 0))
    assert due is not None
    assert due.job_kind is JobKind.WEEKLY
    assert due.key == "2026-12-13"
    assert notif.weekly_due(u, at(2026, 12, 13, 23, 59)) is not None
    assert notif.weekly_due(u, at(2026, 12, 14, 0, 0)) is None


def test_weekly_uses_the_local_weekday() -> None:
    # Saturday 19:00 UTC is Sunday 09:00 at UTC+14.
    u = user("Pacific/Kiritimati", weekly=dt.time(9, 0))
    due = notif.weekly_due(u, at(2026, 12, 12, 19, 0))
    assert due is not None
    assert due.key == "2026-12-13"
    # Sunday 19:00 UTC is only 09:00 Sunday at UTC-10.
    assert notif.weekly_due(user("Pacific/Honolulu"), at(2026, 12, 13, 19, 0)) is None


# --- key expiry -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days_left", "threshold"),
    [(30, None), (8, None), (7, 7), (5, 7), (3, 3), (2, 3), (1, 1), (0, 0), (-4, 0)],
)
def test_expiry_threshold(days_left: int, threshold: int | None) -> None:
    assert notif.expiry_threshold(days_left) == threshold


def test_key_expiry_due_after_morning_time_with_threshold_key() -> None:
    u = user("UTC")
    cred = garmin("2026-12-14")
    assert notif.key_expiry_due(u, cred, at(2026, 12, 7, 6, 59)) is None  # not at night
    due = notif.key_expiry_due(u, cred, at(2026, 12, 7, 7, 0))
    assert due is not None
    assert due.job_kind is JobKind.KEY_EXPIRY
    assert due.key == "exp:2026-12-14:7"
    assert due.payload == {"key": "exp:2026-12-14:7", "expires": "2026-12-14", "threshold": 7}
    # Still the 7-day bucket until 3 days are left.
    later = notif.key_expiry_due(u, cred, at(2026, 12, 10, 12, 0))
    assert later is not None
    assert later.key == "exp:2026-12-14:7"
    three = notif.key_expiry_due(u, cred, at(2026, 12, 11, 12, 0))
    assert three is not None
    assert three.key == "exp:2026-12-14:3"
    expired = notif.key_expiry_due(u, cred, at(2026, 12, 20, 12, 0))
    assert expired is not None
    assert expired.key == "exp:2026-12-14:0"


def test_key_expiry_skips_missing_invalid_and_far_keys() -> None:
    u = user()
    now = at(2026, 12, 7, 12, 0)
    assert notif.key_expiry_due(u, None, now) is None
    assert notif.key_expiry_due(u, garmin(None), now) is None
    assert notif.key_expiry_due(u, garmin("2027-06-01"), now) is None
    assert notif.key_expiry_due(u, garmin("2026-12-08", CredentialStatus.INVALID), now) is None


def test_key_expiry_text_variants() -> None:
    today = dt.date(2026, 12, 7)
    assert "3" in notif.key_expiry_text("en", dt.date(2026, 12, 10), today)
    assert "today" in notif.key_expiry_text("en", today, today)
    assert "expired" in notif.key_expiry_text("en", dt.date(2026, 12, 1), today)


# --- eligibility ------------------------------------------------------------------------


def test_only_active_unblocked_users_get_anything() -> None:
    now = at(2026, 12, 13, 19, 0)  # Sunday: morning is past grace, weekly due
    cred = garmin("2026-12-14")
    assert {d.job_kind for d in notif.due_notifications(user(), cred, now)} == {
        JobKind.WEEKLY,
        JobKind.KEY_EXPIRY,
    }
    assert notif.due_notifications(user(state=OnboardingState.CHATTING), cred, now) == []
    assert notif.due_notifications(user(state=OnboardingState.NEW), cred, now) == []
    blocked = user()
    blocked.bot_blocked_at = now
    assert notif.due_notifications(blocked, cred, now) == []


def test_connect_button_only_for_https(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import config

    button = notif.connect_button("en")
    assert button is not None
    assert button.web_app_url == "https://mini-app.test/#/connect"
    monkeypatch.setenv("MINI_APP_URL", "http://localhost:5173")
    config.get_settings.cache_clear()
    assert notif.connect_button("en") is None


# --- e2e canned LLM defaults --------------------------------------------------------------


async def test_e2e_fake_llm_answers_every_coach_purpose() -> None:
    from app.coach.schemas import ChatReply, Plan, PlanWeek, Session

    llm = FakeLLM(fallback=canned_response)
    task = "sys\n# Context\nx\n\n# Task\nCreate ... dates 2026-12-08..2026-12-21."
    plan = await llm.structured([Msg("system", task)], Plan, purpose=Purpose.PLAN_GENERATE)
    dates = [s.date for s in plan.sessions()]
    assert min(dates) == dt.date(2026, 12, 8)
    assert max(dates) == dt.date(2026, 12, 21)
    assert len(plan.weeks) == 2

    week_task = (
        "# Task\nCreate the detailed sessions for the next training week, 2026-12-14..2026-12-20"
    )
    week = await llm.structured([Msg("system", week_task)], PlanWeek, purpose=Purpose.PLAN_GENERATE)
    assert week.sessions[0].date == dt.date(2026, 12, 14)
    assert len(week.sessions) == 7

    planned = week.sessions[1]
    adjust = f"# Task\nAdjust\nPlanned session JSON: {planned.model_dump_json(by_alias=True)}"
    same = await llm.structured([Msg("system", adjust)], Session, purpose=Purpose.PLAN_ADJUST_DAY)
    assert same == planned

    for purpose in (Purpose.MORNING, Purpose.REVIEW, Purpose.WEEKLY):
        assert await llm.text([Msg("user", "x")], purpose=purpose)
    reply = await llm.structured([Msg("user", "hi")], ChatReply, purpose=Purpose.CHAT_REPLY)
    assert reply.reply
    assert reply.intent == "none"
    wants = await llm.structured(
        [Msg("user", "make me a plan")], ChatReply, purpose=Purpose.CHAT_REPLY
    )
    assert wants.intent == "wants_plan"


def test_review_needs_a_connected_coach_not_a_plan() -> None:
    assert notif.can_review(user(state=OnboardingState.CHATTING))
    assert notif.can_review(user(state=OnboardingState.ACTIVE))
    assert not notif.can_review(user(state=OnboardingState.NEW))
    blocked = user(state=OnboardingState.CHATTING)
    blocked.bot_blocked_at = at(2026, 12, 13, 19, 0)
    assert not notif.can_review(blocked)


def test_e2e_factory_uses_canned_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import config
    from app.llm import factory

    monkeypatch.setenv("APP_ENV", "e2e")
    config.get_settings.cache_clear()
    client = factory.build("sk-e2e")
    assert isinstance(client, FakeLLM)
    assert client.fallback is canned_response
