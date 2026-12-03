"""`FakeGarmin`: in-memory canned data, records calls. Used by tests and APP_ENV=e2e."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.garmin.base import ActivityPage, GarminAuthError, GarminNotFound, GarminToken


@dataclass
class FakeGarmin:
    """Fill the public dicts with fixture JSON. Put an Exception in `errors[method]` to raise it.

    `valid_keys`: keys `exchange_token` accepts (empty set = accept any key).
    """

    valid_keys: set[str] = field(default_factory=set)
    sleep: dict[date, Any] = field(default_factory=dict)
    hrv_by_day: dict[date, Any] = field(default_factory=dict)
    body_battery_data: Any = None
    daily_summaries_data: Any = None
    stress_data: Any = None
    activity_pages: list[ActivityPage] = field(default_factory=list)
    activity_details: dict[str, dict[str, Any]] = field(default_factory=dict)
    fit_files: dict[str, bytes] = field(default_factory=dict)
    hr_zones_data: Any = None
    vo2max_data: Any = None
    profile_settings_data: Any = None
    errors: dict[str, BaseException] = field(default_factory=dict)
    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    token_ttl: timedelta = timedelta(hours=24)

    def _record(self, method: str, *args: Any) -> None:
        self.calls.append((method, args))
        error = self.errors.get(method)
        if error is not None:
            raise error

    def called(self, method: str) -> list[tuple[Any, ...]]:
        return [args for name, args in self.calls if name == method]

    async def exchange_token(self, api_key: str) -> GarminToken:
        self._record("exchange_token")  # never record the key itself
        if self.valid_keys and api_key not in self.valid_keys:
            raise GarminAuthError("invalid api key (fake)")
        return GarminToken(
            bearer=f"fake-bearer-{len(self.calls)}",
            expires_at=datetime.now(UTC) + self.token_ttl,
        )

    async def daily_sleep(self, day: date) -> Any:
        self._record("daily_sleep", day)
        return self.sleep.get(day)

    async def hrv(self, day: date) -> Any:
        self._record("hrv", day)
        return self.hrv_by_day.get(day)

    async def body_battery(self, start: date, end: date) -> Any:
        self._record("body_battery", start, end)
        return self.body_battery_data

    async def daily_summaries(self, start: date, end: date) -> Any:
        self._record("daily_summaries", start, end)
        return self.daily_summaries_data

    async def stress(self, start: date, end: date) -> Any:
        self._record("stress", start, end)
        return self.stress_data

    async def activities(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        cursor: str | None = None,
    ) -> ActivityPage:
        self._record("activities", start, end, cursor)
        if not self.activity_pages:
            return ActivityPage()
        index = int(cursor) if cursor else 0
        return self.activity_pages[index] if index < len(self.activity_pages) else ActivityPage()

    async def activity(self, activity_id: str) -> dict[str, Any]:
        self._record("activity", activity_id)
        try:
            return self.activity_details[activity_id]
        except KeyError:
            raise GarminNotFound(activity_id) from None

    async def activity_fit(self, activity_id: str) -> bytes:
        self._record("activity_fit", activity_id)
        try:
            return self.fit_files[activity_id]
        except KeyError:
            raise GarminNotFound(activity_id) from None

    async def hr_zones(self) -> Any:
        self._record("hr_zones")
        return self.hr_zones_data

    async def vo2max(self, start: date, end: date) -> Any:
        self._record("vo2max", start, end)
        return self.vo2max_data

    async def profile_settings(self) -> Any:
        self._record("profile_settings")
        return self.profile_settings_data
