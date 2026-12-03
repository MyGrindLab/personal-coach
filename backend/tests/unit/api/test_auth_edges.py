"""initData edge cases beyond the main vectors: boundaries, malformed-but-signed payloads,
Telegram's extra `signature` field, hash formatting, and size limits."""

from __future__ import annotations

import hashlib
import hmac
import json
from urllib.parse import urlencode

import pytest

from app.api.auth import (
    MAX_CLOCK_SKEW_S,
    InitDataError,
    parse_authorization,
    validate_init_data,
)
from tests.initdata_signer import TEST_BOT_TOKEN, sign_init_data

USER = {"id": 1001, "first_name": "Ann", "language_code": "en"}
NOW = 1_800_000_000.0


def _ok(raw: str, *, max_age: int = 600) -> int:
    return validate_init_data(raw, bot_token=TEST_BOT_TOKEN, max_age_s=max_age, now=NOW).user.id


def _sign_fields(fields: dict[str, str]) -> str:
    dcs = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", TEST_BOT_TOKEN.encode(), hashlib.sha256).digest()
    return urlencode({**fields, "hash": hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()})


def test_age_boundary_is_inclusive_and_one_second_more_is_rejected() -> None:
    assert _ok(sign_init_data(USER, auth_date=int(NOW) - 600)) == 1001
    with pytest.raises(InitDataError, match="expired"):
        _ok(sign_init_data(USER, auth_date=int(NOW) - 601))


def test_clock_skew_boundary() -> None:
    assert _ok(sign_init_data(USER, auth_date=int(NOW) + MAX_CLOCK_SKEW_S)) == 1001
    with pytest.raises(InitDataError, match="future"):
        _ok(sign_init_data(USER, auth_date=int(NOW) + MAX_CLOCK_SKEW_S + 1))


def test_signature_field_is_part_of_the_signed_data() -> None:
    """Telegram now adds an Ed25519 `signature` field; it is covered by the bot-token hash."""
    raw = sign_init_data(USER, auth_date=int(NOW), extra={"signature": "AbCdEf-_123"})
    assert _ok(raw) == 1001
    tampered = raw.replace("AbCdEf-_123", "XXXXXX-_123")
    with pytest.raises(InitDataError, match="signature"):
        _ok(tampered)


def test_removing_an_extra_signed_field_breaks_the_hash() -> None:
    raw = sign_init_data(USER, auth_date=int(NOW), extra={"start_param": "ref"})
    assert _ok(raw) == 1001
    with pytest.raises(InitDataError):
        _ok(raw.replace("&start_param=ref", ""))


def test_uppercase_hash_is_accepted_and_wrong_length_hash_is_rejected() -> None:
    raw = sign_init_data(USER, auth_date=int(NOW))
    head, _, digest = raw.rpartition("hash=")
    assert _ok(head + "hash=" + digest.upper()) == 1001
    with pytest.raises(InitDataError):
        _ok(head + "hash=" + digest[:-2])
    with pytest.raises(InitDataError):
        _ok(head + "hash=" + digest + "00")
    with pytest.raises(InitDataError):
        _ok(head + "hash=")


@pytest.mark.parametrize("auth_date", ["", "abc", "1.5", "1e9", "-"])
def test_signed_but_non_integer_auth_date_is_rejected(auth_date: str) -> None:
    fields = {"auth_date": auth_date, "user": json.dumps(USER)}
    with pytest.raises(InitDataError):
        _ok(_sign_fields(fields))


def test_signed_without_auth_date_is_rejected() -> None:
    with pytest.raises(InitDataError):
        _ok(_sign_fields({"user": json.dumps(USER)}))


@pytest.mark.parametrize(
    "user_json",
    ["null", "[]", '"1001"', "1001", "{not json", '{"id": 1.5}', '{"id": null}', '{"id": 0}'],
)
def test_signed_but_malformed_user_is_rejected(user_json: str) -> None:
    with pytest.raises(InitDataError):
        _ok(_sign_fields({"auth_date": str(int(NOW)), "user": user_json}))


def test_large_telegram_ids_are_accepted() -> None:
    big = {"id": 7_000_000_000_123, "first_name": "Big"}
    assert _ok(sign_init_data(big, auth_date=int(NOW))) == 7_000_000_000_123


def test_oversized_init_data_is_rejected_before_hashing() -> None:
    raw = sign_init_data(USER, auth_date=int(NOW), extra={"pad": "x" * 9000})
    with pytest.raises(InitDataError, match="too long"):
        _ok(raw)


def test_unicode_and_plus_signs_in_values_survive_round_trip() -> None:
    user = {"id": 1001, "first_name": "Анна+Мария & co=1", "language_code": "ru"}
    data = validate_init_data(
        sign_init_data(user, auth_date=int(NOW)),
        bot_token=TEST_BOT_TOKEN,
        max_age_s=600,
        now=NOW,
    )
    assert data.user.first_name == "Анна+Мария & co=1"
    assert data.user.language_code == "ru"


def test_error_messages_never_contain_the_input() -> None:
    secret_marker = "SECRETMARKER"
    for raw in (
        f"auth_date=1&hash=00&query_id={secret_marker}",
        sign_init_data({"id": 5, "first_name": secret_marker}, auth_date=1),
        f"{secret_marker}",
    ):
        with pytest.raises(InitDataError) as info:
            _ok(raw)
        assert secret_marker not in str(info.value)


@pytest.mark.parametrize("header", ["TMA abc", "tma    abc", "Tma abc\t"])
def test_scheme_is_case_insensitive_and_whitespace_tolerant(header: str) -> None:
    assert parse_authorization(header) == "abc"


@pytest.mark.parametrize("header", ["Bearer abc", "tma", "tma ", "tmaabc", "Basic dGVzdA=="])
def test_other_schemes_are_rejected(header: str) -> None:
    with pytest.raises(InitDataError):
        parse_authorization(header)
