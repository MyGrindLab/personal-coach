"""Garmin Connect Personal API seam (design 5.8).

Responses are only partly documented (design H6), so data methods return raw
JSON (`Any`) and `garmin/mapping.py` maps it defensively.

A client is bound to one user's API key. It obtains a bearer via
`exchange_token`, caches it through the optional `TokenStore`, re-exchanges when
less than 1 hour is left (the reference client's refresh window) or once on a 401.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class GarminToken:
    bearer: str
    expires_at: datetime  # timezone-aware UTC


@dataclass(frozen=True, slots=True)
class ActivityPage:
    items: list[dict[str, Any]] = field(default_factory=list)
    next_cursor: str | None = None


class GarminError(Exception):
    """Base class for Garmin failures."""


class GarminAuthError(GarminError):
    """401/403 on the token exchange (or on a data call right after a fresh exchange):
    the API key is invalid, revoked, or expired."""


class GarminRateLimited(GarminError):
    """429. `retry_after_s` comes from the Retry-After header when present."""

    def __init__(self, message: str = "rate limited", *, retry_after_s: float | None = None):
        super().__init__(message)
        self.retry_after_s = retry_after_s


class GarminUnavailable(GarminError):
    """5xx, timeout, or network error. Retried by the job queue with backoff."""


class GarminNotFound(GarminError):
    """404 for a specific resource (e.g. an activity without a FIT file)."""


class TokenStore(Protocol):
    """Where the client caches its bearer (encrypted in `credentials.bearer_enc`)."""

    async def load(self) -> GarminToken | None: ...

    async def save(self, token: GarminToken) -> None: ...


class GarminClient(Protocol):
    async def exchange_token(self, api_key: str) -> GarminToken:
        """POST .../personal-api-key/token with `Authorization: ApiKey <key>`."""
        ...

    async def daily_sleep(self, day: date) -> Any: ...

    async def hrv(self, day: date) -> Any: ...

    async def body_battery(self, start: date, end: date) -> Any: ...

    async def daily_summaries(self, start: date, end: date) -> Any: ...

    async def stress(self, start: date, end: date) -> Any: ...

    async def activities(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        cursor: str | None = None,
    ) -> ActivityPage: ...

    async def activity(self, activity_id: str) -> dict[str, Any]: ...

    async def activity_fit(self, activity_id: str) -> bytes:
        """The original FIT file (unzipped from Garmin's ZIP download)."""
        ...

    async def hr_zones(self) -> Any: ...

    async def vo2max(self, start: date, end: date) -> Any: ...

    async def profile_settings(self) -> Any: ...
