"""`GarminHttpClient`: the Garmin Connect Personal API over httpx (design 5.8).

Endpoint paths and params follow the official reference client
(github.com/garmin/connect-personal-api-python), which is not a dependency.

Auth: `POST /personalapitoken-service/personal-api/personal-api-key/token` with
`Authorization: ApiKey <key>` returns a bearer JWT (plain-text body, ~24 h). Its
expiry is the JWT `exp` claim (read without verifying the signature, as the
reference client does). The bearer is cached through the `TokenStore` (encrypted
in `credentials.bearer_enc`) and re-exchanged when less than 1 h is left (the
reference client's refresh window) or once after a 401 on a data call.

Retries: 429 and 5xx/network errors are retried in-process with exponential
backoff (honouring `Retry-After`), then surface as `GarminRateLimited` /
`GarminUnavailable` so the job queue retries the whole job later.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import zipfile
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from app.garmin.base import (
    ActivityPage,
    GarminAuthError,
    GarminError,
    GarminNotFound,
    GarminRateLimited,
    GarminToken,
    GarminUnavailable,
    TokenStore,
)
from app.logging import get_logger

log = get_logger(__name__)

TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
REFRESH_WINDOW = timedelta(hours=1)
DEFAULT_TOKEN_TTL = timedelta(hours=24)  # used only if the JWT has no readable `exp`
ACTIVITY_PAGE_SIZE = 100
MAX_FIT_BYTES = 256 * 1024 * 1024
_ZIP_ACCEPT = "application/zip, application/x-zip-compressed, application/octet-stream"

Sleep = Callable[[float], Awaitable[None]]


def jwt_expiry(token: str) -> datetime | None:
    """The `exp` claim of a JWT (signature not verified), or None."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return datetime.fromtimestamp(float(claims["exp"]), tz=UTC)
    except (IndexError, KeyError, TypeError, ValueError, binascii.Error, OverflowError):
        return None


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)


def extract_fit(payload: bytes, max_bytes: int = MAX_FIT_BYTES) -> bytes:
    """Garmin's original-file download is a ZIP holding one `.fit`; accept a bare FIT too."""
    if len(payload) >= 12 and payload[8:12] == b".FIT":
        return payload
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for info in archive.infolist():
                if info.filename.lower().endswith(".fit") and not info.is_dir():
                    if info.file_size > max_bytes:
                        raise GarminError("FIT file in the download is too large")
                    with archive.open(info) as member:
                        data = member.read(max_bytes + 1)
                    if len(data) > max_bytes:
                        raise GarminError("FIT file in the download is too large")
                    return data
    except zipfile.BadZipFile as exc:
        raise GarminError("activity download is not a ZIP or FIT file") from exc
    raise GarminNotFound("activity download contains no FIT file")


class GarminHttpClient:
    """Bound to one user's API key. Construct only via `app.garmin.factory.build`."""

    def __init__(
        self,
        *,
        api_key: str,
        token_store: TokenStore | None = None,
        base_url: str,
        timeout_s: float = 30.0,
        max_retries: int = 3,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 30.0,
        sleep: Sleep = asyncio.sleep,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._store = token_store
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._backoff_base_s = backoff_base_s
        self._backoff_max_s = backoff_max_s
        self._sleep = sleep
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s), follow_redirects=False
        )
        self._token: GarminToken | None = None

    def __repr__(self) -> str:  # never show the key
        return f"GarminHttpClient(base_url={self._base_url!r})"

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> GarminHttpClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # --- transport -------------------------------------------------------------

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, self._backoff_max_s)
        return float(min(self._backoff_base_s * 2**attempt, self._backoff_max_s))

    async def _send(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str],
        params: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        """One logical request with 429/5xx/network retries. Returns any non-retryable response."""
        url = f"{self._base_url}{path}"
        attempt = 0
        while True:
            try:
                response = await self._http.request(
                    method, url, headers=dict(headers), params=params
                )
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise GarminUnavailable(f"{method} {path}: {type(exc).__name__}") from exc
                await self._sleep(self._backoff(attempt, None))
                attempt += 1
                continue
            status = response.status_code
            if status == 429 or status >= 500:
                retry_after = _retry_after(response)
                if attempt >= self._max_retries:
                    if status == 429:
                        raise GarminRateLimited(f"{method} {path}: 429", retry_after_s=retry_after)
                    raise GarminUnavailable(f"{method} {path}: HTTP {status}")
                log.info("garmin.retry", path=path, status=status, attempt=attempt + 1)
                await self._sleep(self._backoff(attempt, retry_after))
                attempt += 1
                continue
            return response

    # --- auth ------------------------------------------------------------------

    async def exchange_token(self, api_key: str) -> GarminToken:
        response = await self._send(
            "POST", TOKEN_PATH, headers={"Accept": "*/*", "Authorization": f"ApiKey {api_key}"}
        )
        if response.status_code in (400, 401, 403):
            raise GarminAuthError(f"token exchange rejected: HTTP {response.status_code}")
        if response.status_code >= 300:
            raise GarminError(f"token exchange failed: HTTP {response.status_code}")
        bearer, expires_at = self._parse_token_body(response)
        if not bearer:
            raise GarminError("token exchange returned an empty token")
        return GarminToken(bearer=bearer, expires_at=expires_at)

    @staticmethod
    def _parse_token_body(response: httpx.Response) -> tuple[str, datetime]:
        body = response.text.strip()
        bearer = body
        expires_at: datetime | None = None
        if body.startswith("{"):  # defensive: a JSON body instead of the documented plain JWT
            try:
                data = json.loads(body)
            except ValueError:
                data = {}
            if isinstance(data, dict):
                bearer = str(data.get("access_token") or data.get("token") or "")
                expires_in = data.get("expires_in")
                if isinstance(expires_in, int | float) and not isinstance(expires_in, bool):
                    expires_at = datetime.now(UTC) + timedelta(seconds=float(expires_in))
        elif body.startswith('"') and body.endswith('"'):
            bearer = body.strip('"')
        expires_at = jwt_expiry(bearer) or expires_at or datetime.now(UTC) + DEFAULT_TOKEN_TTL
        return bearer, expires_at

    @staticmethod
    def _fresh(token: GarminToken | None) -> bool:
        return token is not None and token.expires_at - datetime.now(UTC) > REFRESH_WINDOW

    async def _bearer(self, *, force: bool = False) -> str:
        if not force and not self._fresh(self._token) and self._store is not None:
            self._token = await self._store.load()
        if force or not self._fresh(self._token):
            self._token = await self.exchange_token(self._api_key)
            if self._store is not None:
                await self._store.save(self._token)
        assert self._token is not None
        return self._token.bearer

    async def _get(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        accept: str = "application/json",
    ) -> httpx.Response:
        bearer = await self._bearer()
        for refreshed in (False, True):
            headers = {"Accept": accept, "Authorization": f"Bearer {bearer}"}
            response = await self._send("GET", path, headers=headers, params=params)
            if response.status_code == 401 and not refreshed:
                bearer = await self._bearer(force=True)
                continue
            break
        status = response.status_code
        if status in (401, 403):
            raise GarminAuthError(f"GET {path}: HTTP {status}")
        if status == 404:
            raise GarminNotFound(f"GET {path}: 404")
        if status >= 300:
            raise GarminError(f"GET {path}: HTTP {status}")
        return response

    async def _json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        response = await self._get(path, params=params)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise GarminError(f"GET {path}: invalid JSON") from exc

    # --- data ------------------------------------------------------------------

    async def daily_sleep(self, day: date) -> Any:
        return await self._json("/sleep-service/sleep/dailySleep", {"date": day.isoformat()})

    async def hrv(self, day: date) -> Any:
        return await self._json(f"/hrv-service/hrv/{day.isoformat()}")

    async def body_battery(self, start: date, end: date) -> Any:
        return await self._json(
            "/wellness-service/wellness/bodyBattery/reports/daily",
            {"startDate": start.isoformat(), "endDate": end.isoformat()},
        )

    async def daily_summaries(self, start: date, end: date) -> Any:
        return await self._json(
            "/usersummary-service/v2/dailysummaries",
            {"startDate": start.isoformat(), "endDate": end.isoformat()},
        )

    async def stress(self, start: date, end: date) -> Any:
        return await self._json(
            f"/usersummary-service/stats/stress/daily/{start.isoformat()}/{end.isoformat()}"
        )

    async def activities(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        cursor: str | None = None,
    ) -> ActivityPage:
        """One page of the activity search. `cursor` is the result offset."""
        offset = int(cursor) if cursor and cursor.isdecimal() else 0
        params: dict[str, Any] = {"start": offset, "limit": ACTIVITY_PAGE_SIZE}
        if start is not None:
            params["startDate"] = start.date().isoformat()
        if end is not None:
            params["endDate"] = end.date().isoformat()
        data = await self._json("/activitylist-service/activities/search/activities", params)
        if isinstance(data, dict):  # defensive: a wrapped list
            data = data.get("activityList") or data.get("activities") or data.get("data") or []
        items = [item for item in data or [] if isinstance(item, dict)]
        next_cursor = str(offset + len(items)) if len(items) >= ACTIVITY_PAGE_SIZE else None
        return ActivityPage(items=items, next_cursor=next_cursor)

    async def activity(self, activity_id: str) -> dict[str, Any]:
        data = await self._json(f"/activity-service/activity/{_activity_id(activity_id)}")
        return data if isinstance(data, dict) else {}

    async def activity_fit(self, activity_id: str) -> bytes:
        response = await self._get(
            f"/download-service/files/activity/{_activity_id(activity_id)}", accept=_ZIP_ACCEPT
        )
        if not response.content:
            raise GarminNotFound("empty activity download")
        return await asyncio.to_thread(extract_fit, response.content)

    async def hr_zones(self) -> Any:
        return await self._json("/biometric-service/heartRateZones/v2")

    async def vo2max(self, start: date, end: date) -> Any:
        return await self._json(
            f"/metrics-service/metrics/maxmet/daily/{start.isoformat()}/{end.isoformat()}"
        )

    async def profile_settings(self) -> Any:
        return await self._json("/userprofile-service/userprofile/settings")


def _activity_id(activity_id: str) -> str:
    value = str(activity_id)
    if not value.isascii() or not value.isdecimal() or int(value) <= 0:
        raise GarminNotFound("activity id must be a positive integer")
    return value
