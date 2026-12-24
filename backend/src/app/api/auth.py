"""Telegram Mini App `initData` validation (design section 4).

Pure functions, no I/O: `validate_init_data` checks the HMAC signature and the
`auth_date` age and returns the Telegram user. Allowlist and `users`-row checks
live in `api/deps.py`.

Algorithm (core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app):
parse the query string, remove `hash`, sort the remaining `key=value` pairs by key,
join them with `\\n` (the data-check string). `secret = HMAC_SHA256(key=b"WebAppData",
msg=bot_token)`; the data is valid iff `hex(HMAC_SHA256(secret, dcs)) == hash`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

AUTH_SCHEME = "tma"
# Accept an `auth_date` this far in the future (client/server clock skew).
MAX_CLOCK_SKEW_S = 60
_MAX_INIT_DATA_LEN = 8192


class InitDataError(Exception):
    """initData is missing, malformed, wrongly signed, or too old. Never carries the data."""


@dataclass(frozen=True, slots=True)
class TelegramUser:
    id: int
    first_name: str | None
    language_code: str | None


@dataclass(frozen=True, slots=True)
class InitData:
    user: TelegramUser
    auth_date: int


def secret_key(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def data_check_string(pairs: dict[str, str]) -> str:
    return "\n".join(f"{key}={pairs[key]}" for key in sorted(pairs))


def parse_authorization(header: str | None) -> str:
    """`tma <initData>` -> `<initData>`."""
    if not header:
        raise InitDataError("missing Authorization header")
    scheme, _, value = header.strip().partition(" ")
    if scheme.lower() != AUTH_SCHEME or not value.strip():
        raise InitDataError("expected `Authorization: tma <initData>`")
    return value.strip()


def _parse_pairs(raw: str) -> dict[str, str]:
    if len(raw) > _MAX_INIT_DATA_LEN:
        raise InitDataError("initData too long")
    try:
        items = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise InitDataError("initData is not a query string") from exc
    pairs: dict[str, str] = {}
    for key, value in items:
        if key in pairs:
            raise InitDataError("duplicate initData field")
        pairs[key] = value
    return pairs


def _parse_user(raw_user: str | None) -> TelegramUser:
    if raw_user is None:
        raise InitDataError("initData has no user")
    try:
        data = json.loads(raw_user)
    except ValueError as exc:
        raise InitDataError("initData user is not JSON") from exc
    if not isinstance(data, dict):
        raise InitDataError("initData user is not an object")
    user_id = data.get("id")
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise InitDataError("initData user has no id")
    first_name = data.get("first_name")
    language_code = data.get("language_code")
    return TelegramUser(
        id=user_id,
        first_name=first_name if isinstance(first_name, str) else None,
        language_code=language_code if isinstance(language_code, str) else None,
    )


def validate_init_data(
    raw: str,
    *,
    bot_token: str,
    max_age_s: int,
    now: float | None = None,
) -> InitData:
    """Verify signature and freshness. Raises `InitDataError` on any problem."""
    if not bot_token:
        raise InitDataError("bot token is not configured")
    pairs = _parse_pairs(raw)
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise InitDataError("initData has no hash")
    expected = hmac.new(
        secret_key(bot_token), data_check_string(pairs).encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, received_hash.lower()):
        raise InitDataError("initData signature mismatch")

    try:
        auth_date = int(pairs.get("auth_date", ""))
    except ValueError as exc:
        raise InitDataError("initData has no valid auth_date") from exc
    current = time.time() if now is None else now
    if current - auth_date > max_age_s:
        raise InitDataError("initData expired")
    if auth_date - current > MAX_CLOCK_SKEW_S:
        raise InitDataError("initData auth_date is in the future")

    return InitData(user=_parse_user(pairs.get("user")), auth_date=auth_date)
