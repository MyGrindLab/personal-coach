"""Test-only Telegram initData signer, written independently of `app.api.auth`.

Follows core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app:
data-check-string = sorted `key=value` lines (all fields except `hash`);
secret = HMAC_SHA256(key="WebAppData", msg=bot_token); hash = hex HMAC_SHA256(secret, dcs).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import urlencode

TEST_BOT_TOKEN = "123456:TEST-TOKEN-not-real"  # same as tests/conftest.py


def sign_init_data(
    user: dict[str, Any] | None,
    *,
    bot_token: str = TEST_BOT_TOKEN,
    auth_date: int | None = None,
    extra: dict[str, str] | None = None,
) -> str:
    fields: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAE-test-query",
    }
    if user is not None:
        fields["user"] = json.dumps(user, separators=(",", ":"), ensure_ascii=False)
    fields.update(extra or {})
    dcs = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def auth_header(telegram_id: int, **kwargs: Any) -> dict[str, str]:
    user = {"id": telegram_id, "first_name": "Test", "language_code": "en"}
    return {"Authorization": f"tma {sign_init_data(user, **kwargs)}"}
