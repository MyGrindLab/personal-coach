"""The only place a `GarminClient` is constructed.

Production builds `app.garmin.client.GarminHttpClient(api_key=..., token_store=...,
base_url=...)`. Tests swap the builder with `override(...)` (see the `fake_garmin`
fixture), so no test can reach Garmin. With `APP_ENV=e2e` (and no override) `build`
returns a `FakeGarmin` with no data: a key containing `invalid` fails the token
exchange (GarminAuthError), one containing `down` raises GarminUnavailable.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from app.config import get_settings
from app.garmin.base import GarminAuthError, GarminClient, GarminUnavailable, TokenStore
from app.garmin.fake import FakeGarmin
from app.logging import register_secret

GarminBuilder = Callable[[str, TokenStore | None], GarminClient]
"""(api_key, token_store) -> client"""


def _http_builder(api_key: str, token_store: TokenStore | None) -> GarminClient:
    module = importlib.import_module("app.garmin.client")
    client: GarminClient = module.GarminHttpClient(
        api_key=api_key,
        token_store=token_store,
        base_url=get_settings().garmin_api_base,
    )
    return client


def _e2e_client(api_key: str) -> GarminClient:
    """APP_ENV=e2e: never reach Garmin. Mirrors the Mini App mocks' magic keys."""
    fake = FakeGarmin()
    lowered = api_key.lower()
    if "invalid" in lowered:
        fake.errors["exchange_token"] = GarminAuthError("invalid api key (e2e fake)")
    elif "down" in lowered:
        fake.errors["exchange_token"] = GarminUnavailable("garmin unavailable (e2e fake)")
    return fake


_builder: GarminBuilder | None = None
"""An active `override`, else None (= the environment's default builder)."""


def build(api_key: str, token_store: TokenStore | None = None) -> GarminClient:
    register_secret(api_key)  # Garmin keys have no recognizable shape; scrub them verbatim
    if _builder is not None:
        return _builder(api_key, token_store)
    if get_settings().is_e2e:
        return _e2e_client(api_key)
    return _http_builder(api_key, token_store)


@contextmanager
def override(builder: GarminBuilder | GarminClient) -> Iterator[None]:
    """Use `builder` (or always return the given client) inside the block."""
    global _builder
    previous = _builder
    if callable(builder):
        _builder = builder
    else:
        client = builder
        _builder = lambda _key, _store: client  # noqa: E731
    try:
        yield
    finally:
        _builder = previous
