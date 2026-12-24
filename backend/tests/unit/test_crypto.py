from __future__ import annotations

import pytest
from sqlalchemy.dialects import postgresql

from app import crypto
from app.crypto import (
    Crypto,
    CryptoConfigError,
    DecryptionError,
    EncryptedJSON,
    EncryptedText,
    generate_key,
    last4,
)

DIALECT = postgresql.dialect()  # type: ignore[no-untyped-call]


def test_round_trip_unicode() -> None:
    c = Crypto([generate_key()])
    plaintext = "болит колено 🦵 after 10 km"
    token = c.encrypt(plaintext)
    assert token != plaintext
    assert plaintext not in token
    assert c.decrypt(token) == plaintext


def test_same_plaintext_encrypts_differently() -> None:
    c = Crypto([generate_key()])
    assert c.encrypt("sk-secret") != c.encrypt("sk-secret")


def test_wrong_key_raises_decryption_error() -> None:
    token = Crypto([generate_key()]).encrypt("secret")
    with pytest.raises(DecryptionError):
        Crypto([generate_key()]).decrypt(token)


def test_tampered_token_raises_decryption_error() -> None:
    c = Crypto([generate_key()])
    token = c.encrypt("secret")
    with pytest.raises(DecryptionError):
        c.decrypt(token[:-4] + "AAAA")


def test_key_rotation() -> None:
    old_key, new_key = generate_key(), generate_key()
    old_only = Crypto([old_key])
    rotated_ring = Crypto([new_key, old_key])  # new key first: it encrypts
    new_only = Crypto([new_key])

    legacy_token = old_only.encrypt("api-key")
    # Old data stays readable after a new key is prepended.
    assert rotated_ring.decrypt(legacy_token) == "api-key"
    # New writes use the new key only.
    assert new_only.decrypt(rotated_ring.encrypt("fresh")) == "fresh"
    # rotate() re-encrypts old data under the new key, so the old key can be retired.
    rotated = rotated_ring.rotate(legacy_token)
    assert new_only.decrypt(rotated) == "api-key"
    with pytest.raises(DecryptionError):
        old_only.decrypt(rotated)


def test_rotate_unknown_token_raises() -> None:
    with pytest.raises(DecryptionError):
        Crypto([generate_key()]).rotate(Crypto([generate_key()]).encrypt("x"))


@pytest.mark.parametrize("keys", [[], ["not-a-fernet-key"], ["ключ"]])
def test_bad_key_config(keys: list[str]) -> None:
    with pytest.raises(CryptoConfigError):
        Crypto(keys)


def test_settings_keyring_uses_comma_separated_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = generate_key(), generate_key()
    monkeypatch.setenv("ENCRYPTION_KEYS", f" {first} , {second} ")
    token = Crypto([second]).encrypt("from-old-key")
    assert crypto.decrypt(token) == "from-old-key"
    assert Crypto([first]).decrypt(crypto.encrypt("new")) == "new"


def test_missing_env_key_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENCRYPTION_KEYS", "<output of make gen-key>")
    with pytest.raises(CryptoConfigError):
        crypto.encrypt("x")


def test_encrypted_text_type() -> None:
    column_type = EncryptedText()
    stored = column_type.process_bind_param("check-in text", DIALECT)
    assert stored is not None
    assert "check-in" not in stored
    assert column_type.process_result_value(stored, DIALECT) == "check-in text"
    assert column_type.process_bind_param(None, DIALECT) is None
    assert column_type.process_result_value(None, DIALECT) is None


def test_encrypted_json_type() -> None:
    column_type = EncryptedJSON()
    value = {"injuries": ["колено"], "medications": None, "n": 1}
    stored = column_type.process_bind_param(value, DIALECT)
    assert stored is not None
    assert "колено" not in stored
    assert column_type.process_result_value(stored, DIALECT) == value


@pytest.mark.parametrize(("secret", "expected"), [("sk-abcdef1234", "1234"), ("abc", "")])
def test_last4(secret: str, expected: str) -> None:
    assert last4(secret) == expected
