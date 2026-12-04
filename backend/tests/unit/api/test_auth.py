"""initData validation (design section 4) against a public vector and self-signed vectors."""

from __future__ import annotations

import time
from urllib.parse import parse_qsl, urlencode

import pytest

from app.api.auth import (
    InitData,
    InitDataError,
    data_check_string,
    parse_authorization,
    validate_init_data,
)
from tests.initdata_signer import TEST_BOT_TOKEN, sign_init_data

# Publicly documented example (Telegram Mini Apps community docs, init-data validation).
PUBLIC_TOKEN = "5768337691:AAH5YkoiEuPk8-FZa32hStHTqXiLPtAEhx8"
PUBLIC_INIT_DATA = (
    "query_id=AAHdF6IQAAAAAN0XohDhrOrc"
    "&user=%7B%22id%22%3A279058397%2C%22first_name%22%3A%22Vladislav%22%2C%22last_name%22"
    "%3A%22Kibenko%22%2C%22username%22%3A%22vdkfrost%22%2C%22language_code%22%3A%22ru%22"
    "%2C%22is_premium%22%3Atrue%7D"
    "&auth_date=1662771648"
    "&hash=c501b71e775f74ce10e377dea85a7ea24ecd640b223ea86dfe453e0eaed2e2b2"
)
PUBLIC_AUTH_DATE = 1662771648
USER = {"id": 1001, "first_name": "Анна", "language_code": "ru"}


def _validate(
    raw: str, *, token: str = TEST_BOT_TOKEN, max_age: int = 86400, now: float | None = None
) -> InitData:
    return validate_init_data(raw, bot_token=token, max_age_s=max_age, now=now)


def test_public_vector_is_valid() -> None:
    data = _validate(PUBLIC_INIT_DATA, token=PUBLIC_TOKEN, now=PUBLIC_AUTH_DATE + 60)
    assert data.user.id == 279058397
    assert data.user.first_name == "Vladislav"
    assert data.user.language_code == "ru"
    assert data.auth_date == PUBLIC_AUTH_DATE


def test_public_vector_with_another_token_is_rejected() -> None:
    with pytest.raises(InitDataError):
        _validate(PUBLIC_INIT_DATA, token=TEST_BOT_TOKEN, now=PUBLIC_AUTH_DATE + 60)


def test_public_vector_is_expired_after_max_age() -> None:
    with pytest.raises(InitDataError, match="expired"):
        _validate(PUBLIC_INIT_DATA, token=PUBLIC_TOKEN, now=PUBLIC_AUTH_DATE + 86401)
    # exactly at the limit is still valid
    _validate(PUBLIC_INIT_DATA, token=PUBLIC_TOKEN, now=PUBLIC_AUTH_DATE + 86400)


def test_self_signed_vector_with_unicode_and_extra_fields() -> None:
    raw = sign_init_data(USER, extra={"chat_type": "private", "signature": "abc"})
    data = _validate(raw)
    assert data.user.id == 1001
    assert data.user.first_name == "Анна"


def test_field_order_does_not_matter() -> None:
    pairs = parse_qsl(sign_init_data(USER))
    assert _validate(urlencode(list(reversed(pairs)))).user.id == 1001


@pytest.mark.parametrize("field", ["user", "auth_date", "query_id"])
def test_tampered_field_is_rejected(field: str) -> None:
    pairs = dict(parse_qsl(sign_init_data(USER)))
    pairs[field] = pairs[field].replace("1", "2") + "x"
    with pytest.raises(InitDataError):
        _validate(urlencode(pairs))


def test_bad_hash_is_rejected() -> None:
    pairs = dict(parse_qsl(sign_init_data(USER)))
    pairs["hash"] = "0" * 64
    with pytest.raises(InitDataError, match="signature"):
        _validate(urlencode(pairs))


def test_missing_hash_is_rejected() -> None:
    pairs = dict(parse_qsl(sign_init_data(USER)))
    del pairs["hash"]
    with pytest.raises(InitDataError, match="no hash"):
        _validate(urlencode(pairs))


def test_expired_auth_date_is_rejected() -> None:
    raw = sign_init_data(USER, auth_date=int(time.time()) - 3600)
    with pytest.raises(InitDataError, match="expired"):
        _validate(raw, max_age=600)


def test_future_auth_date_is_rejected() -> None:
    raw = sign_init_data(USER, auth_date=int(time.time()) + 3600)
    with pytest.raises(InitDataError, match="future"):
        _validate(raw)


@pytest.mark.parametrize(
    "user",
    [None, {"first_name": "no id"}, {"id": "1001"}, {"id": True}, {"id": -5}],
)
def test_signed_but_unusable_user_is_rejected(user: dict[str, object] | None) -> None:
    with pytest.raises(InitDataError):
        _validate(sign_init_data(user))


def test_duplicate_fields_are_rejected() -> None:
    raw = sign_init_data(USER) + "&auth_date=1"
    with pytest.raises(InitDataError):
        _validate(raw)


@pytest.mark.parametrize("raw", ["", "not a query string", "a=1&&b"])
def test_garbage_is_rejected(raw: str) -> None:
    with pytest.raises(InitDataError):
        _validate(raw)


def test_unconfigured_bot_token_rejects_everything() -> None:
    with pytest.raises(InitDataError):
        _validate(sign_init_data(USER), token="")


def test_data_check_string_is_sorted_and_newline_joined() -> None:
    assert data_check_string({"b": "2", "a": "1", "c": "x=y"}) == "a=1\nb=2\nc=x=y"


@pytest.mark.parametrize(
    ("header", "expected"),
    [("tma abc=1", "abc=1"), ("TMA  abc=1 ", "abc=1")],
)
def test_parse_authorization(header: str, expected: str) -> None:
    assert parse_authorization(header) == expected


@pytest.mark.parametrize("header", [None, "", "tma", "Bearer abc", "tma "])
def test_parse_authorization_rejects(header: str | None) -> None:
    with pytest.raises(InitDataError):
        parse_authorization(header)
