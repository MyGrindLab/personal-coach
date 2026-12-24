"""GarminHttpClient over respx: token exchange/caching, 401 re-exchange, backoff, endpoints."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import respx

from app.garmin.base import (
    GarminAuthError,
    GarminNotFound,
    GarminRateLimited,
    GarminToken,
    GarminUnavailable,
)
from app.garmin.client import TOKEN_PATH, GarminHttpClient, extract_fit, jwt_expiry
from tests.fitgen import build_fit

BASE = "https://garmin.test"
KEY = "user-api-key-1234"


def make_jwt(expires_at: datetime, marker: str = "a") -> str:
    def b64(obj: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'RS256'})}.{b64({'exp': int(expires_at.timestamp()), 'm': marker})}.sig"


class MemoryStore:
    def __init__(self, token: GarminToken | None = None) -> None:
        self.token = token
        self.saves = 0

    async def load(self) -> GarminToken | None:
        return self.token

    async def save(self, token: GarminToken) -> None:
        self.token = token
        self.saves += 1


async def _no_sleep(_seconds: float) -> None:
    return None


class SleepRecorder:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def client(store: MemoryStore | None = None, **kwargs: object) -> GarminHttpClient:
    kwargs.setdefault("sleep", _no_sleep)
    return GarminHttpClient(api_key=KEY, token_store=store, base_url=BASE, **kwargs)  # type: ignore[arg-type]


def in_hours(hours: float) -> datetime:
    return datetime.now(UTC) + timedelta(hours=hours)


def test_jwt_expiry() -> None:
    expires = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    assert jwt_expiry(make_jwt(expires)) == expires
    assert jwt_expiry("not-a-jwt") is None


@respx.mock
async def test_exchange_sends_api_key_and_reads_jwt_expiry() -> None:
    expires = in_hours(24).replace(microsecond=0)
    route = respx.post(f"{BASE}{TOKEN_PATH}").respond(200, text=make_jwt(expires) + "\n")
    token = await client().exchange_token(KEY)
    assert route.calls.last.request.headers["Authorization"] == f"ApiKey {KEY}"
    assert token.expires_at == expires
    assert token.bearer.count(".") == 2


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
async def test_invalid_key_raises_auth_error(status: int) -> None:
    respx.post(f"{BASE}{TOKEN_PATH}").respond(status)
    with pytest.raises(GarminAuthError):
        await client().exchange_token("bad")


@respx.mock
async def test_token_is_exchanged_once_and_cached_in_store() -> None:
    store = MemoryStore()
    token_route = respx.post(f"{BASE}{TOKEN_PATH}").respond(200, text=make_jwt(in_hours(24)))
    hrv_route = respx.get(f"{BASE}/hrv-service/hrv/2026-11-30").respond(200, json={"x": 1})
    c = client(store)
    assert await c.hrv(date(2026, 11, 30)) == {"x": 1}
    assert await c.hrv(date(2026, 11, 30)) == {"x": 1}
    assert token_route.call_count == 1
    assert store.saves == 1
    assert hrv_route.calls.last.request.headers["Authorization"] == f"Bearer {store.token.bearer}"  # type: ignore[union-attr]

    # A new client (next job) reuses the stored bearer without exchanging.
    await client(store).hrv(date(2026, 11, 30))
    assert token_route.call_count == 1


@respx.mock
async def test_reexchanges_when_less_than_an_hour_left() -> None:
    store = MemoryStore(
        GarminToken(bearer=make_jwt(in_hours(0.5), "old"), expires_at=in_hours(0.5))
    )
    fresh = make_jwt(in_hours(24), "new")
    token_route = respx.post(f"{BASE}{TOKEN_PATH}").respond(200, text=fresh)
    route = respx.get(f"{BASE}/biometric-service/heartRateZones/v2").respond(200, json=[])
    await client(store).hr_zones()
    assert token_route.call_count == 1
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {fresh}"
    assert store.token is not None
    assert store.token.bearer == fresh


@respx.mock
async def test_401_on_data_call_reexchanges_once_and_retries() -> None:
    store = MemoryStore(GarminToken(bearer="stale", expires_at=in_hours(20)))
    fresh = make_jwt(in_hours(24))
    token_route = respx.post(f"{BASE}{TOKEN_PATH}").respond(200, text=fresh)
    route = respx.get(f"{BASE}/hrv-service/hrv/2026-11-30")
    route.side_effect = [httpx.Response(401), httpx.Response(200, json={"ok": True})]
    assert await client(store).hrv(date(2026, 11, 30)) == {"ok": True}
    assert token_route.call_count == 1
    assert route.calls[0].request.headers["Authorization"] == "Bearer stale"
    assert route.calls[1].request.headers["Authorization"] == f"Bearer {fresh}"


@respx.mock
async def test_second_401_raises_auth_error() -> None:
    store = MemoryStore(GarminToken(bearer="stale", expires_at=in_hours(20)))
    token_route = respx.post(f"{BASE}{TOKEN_PATH}").respond(200, text=make_jwt(in_hours(24)))
    respx.get(f"{BASE}/hrv-service/hrv/2026-11-30").respond(401)
    with pytest.raises(GarminAuthError):
        await client(store).hrv(date(2026, 11, 30))
    assert token_route.call_count == 1  # re-exchanged once, not in a loop


@respx.mock
async def test_429_backs_off_with_retry_after_then_succeeds() -> None:
    store = MemoryStore(GarminToken(bearer="b", expires_at=in_hours(20)))
    route = respx.get(f"{BASE}/hrv-service/hrv/2026-11-30")
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(503),
        httpx.Response(200, json={"ok": 1}),
    ]
    sleeper = SleepRecorder()
    assert await client(store, sleep=sleeper, backoff_base_s=2.0).hrv(date(2026, 11, 30)) == {
        "ok": 1
    }
    assert sleeper.delays == [7.0, 4.0]  # Retry-After honoured, then exponential (2 * 2**1)


@respx.mock
async def test_429_exhausted_raises_rate_limited() -> None:
    store = MemoryStore(GarminToken(bearer="b", expires_at=in_hours(20)))
    route = respx.get(f"{BASE}/hrv-service/hrv/2026-11-30").respond(
        429, headers={"Retry-After": "120"}
    )
    with pytest.raises(GarminRateLimited) as raised:
        await client(store, max_retries=2).hrv(date(2026, 11, 30))
    assert route.call_count == 3
    assert raised.value.retry_after_s == 120.0


@respx.mock
async def test_5xx_and_network_errors_raise_unavailable() -> None:
    store = MemoryStore(GarminToken(bearer="b", expires_at=in_hours(20)))
    respx.get(f"{BASE}/hrv-service/hrv/2026-11-30").respond(502)
    with pytest.raises(GarminUnavailable):
        await client(store, max_retries=1).hrv(date(2026, 11, 30))
    respx.get(f"{BASE}/hrv-service/hrv/2026-11-29").mock(side_effect=httpx.ConnectTimeout("t"))
    with pytest.raises(GarminUnavailable):
        await client(store, max_retries=1).hrv(date(2026, 11, 29))


@respx.mock
async def test_404_raises_not_found() -> None:
    store = MemoryStore(GarminToken(bearer="b", expires_at=in_hours(20)))
    respx.get(f"{BASE}/activity-service/activity/5").respond(404)
    with pytest.raises(GarminNotFound):
        await client(store).activity("5")


@respx.mock
async def test_endpoint_paths_and_params() -> None:
    store = MemoryStore(GarminToken(bearer="b", expires_at=in_hours(20)))
    s, e = date(2026, 11, 28), date(2026, 11, 30)
    routes = {
        "sleep": respx.get(f"{BASE}/sleep-service/sleep/dailySleep", params={"date": "2026-11-30"}),
        "bb": respx.get(
            f"{BASE}/wellness-service/wellness/bodyBattery/reports/daily",
            params={"startDate": "2026-11-28", "endDate": "2026-11-30"},
        ),
        "sum": respx.get(
            f"{BASE}/usersummary-service/v2/dailysummaries",
            params={"startDate": "2026-11-28", "endDate": "2026-11-30"},
        ),
        "stress": respx.get(f"{BASE}/usersummary-service/stats/stress/daily/2026-11-28/2026-11-30"),
        "vo2": respx.get(f"{BASE}/metrics-service/metrics/maxmet/daily/2026-11-28/2026-11-30"),
        "profile": respx.get(f"{BASE}/userprofile-service/userprofile/settings"),
    }
    for route in routes.values():
        route.respond(200, json={})
    c = client(store)
    await c.daily_sleep(e)
    await c.body_battery(s, e)
    await c.daily_summaries(s, e)
    await c.stress(s, e)
    await c.vo2max(s, e)
    await c.profile_settings()
    assert all(route.called for route in routes.values())


@respx.mock
async def test_activities_paginates_by_offset() -> None:
    store = MemoryStore(GarminToken(bearer="b", expires_at=in_hours(20)))
    route = respx.get(f"{BASE}/activitylist-service/activities/search/activities")
    route.side_effect = [
        httpx.Response(200, json=[{"activityId": i} for i in range(100)]),
        httpx.Response(200, json=[{"activityId": 100}]),
    ]
    c = client(store)
    start = datetime(2026, 11, 1, tzinfo=UTC)
    first = await c.activities(start, datetime(2026, 11, 30, tzinfo=UTC))
    assert len(first.items) == 100
    assert first.next_cursor == "100"
    second = await c.activities(start, None, cursor=first.next_cursor)
    assert second.next_cursor is None
    params = route.calls[0].request.url.params
    assert params["start"] == "0"
    assert params["limit"] == "100"
    assert params["startDate"] == "2026-11-01"
    assert params["endDate"] == "2026-11-30"
    assert route.calls[1].request.url.params["start"] == "100"


@respx.mock
async def test_activity_fit_unzips_download() -> None:
    store = MemoryStore(GarminToken(bearer="b", expires_at=in_hours(20)))
    fit = build_fit(datetime(2026, 11, 30, 6, tzinfo=UTC))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("17001_ACTIVITY.fit", fit)
    route = respx.get(f"{BASE}/download-service/files/activity/17001").respond(
        200, content=buffer.getvalue()
    )
    assert await client(store).activity_fit("17001") == fit
    assert "application/zip" in route.calls.last.request.headers["Accept"]


async def test_activity_fit_rejects_non_numeric_id() -> None:
    with pytest.raises(GarminNotFound):
        await client(MemoryStore()).activity_fit("../etc")


def test_extract_fit_accepts_bare_fit_and_rejects_empty_zip() -> None:
    fit = build_fit(datetime(2026, 11, 30, 6, tzinfo=UTC))
    assert extract_fit(fit) == fit
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "x")
    with pytest.raises(GarminNotFound):
        extract_fit(buffer.getvalue())


def test_repr_hides_key() -> None:
    assert KEY not in repr(client())
