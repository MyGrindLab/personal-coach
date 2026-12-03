"""App-level encryption at rest (design H2, section 8).

`MultiFernet(ENCRYPTION_KEYS)`: the first key encrypts, every key decrypts, so
keys can be rotated by prepending a new one and re-encrypting with `rotate()`.

Columns use the `EncryptedText` / `EncryptedJSON` TypeDecorators: the ORM sees
plaintext, Postgres stores a Fernet token in a TEXT column.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import Text
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator

from app.config import get_settings


class CryptoConfigError(RuntimeError):
    """ENCRYPTION_KEYS is missing or holds an invalid Fernet key."""


class DecryptionError(Exception):
    """A token could not be decrypted with any configured key (wrong key or tampered data)."""


def generate_key() -> str:
    """A fresh Fernet key (urlsafe base64, 32 bytes)."""
    return Fernet.generate_key().decode("ascii")


class Crypto:
    def __init__(self, keys: Sequence[str]) -> None:
        if not keys:
            raise CryptoConfigError("ENCRYPTION_KEYS is empty; generate one with `make gen-key`")
        try:
            fernets = [Fernet(key.encode("ascii")) for key in keys]
        except (ValueError, UnicodeEncodeError) as exc:
            raise CryptoConfigError("ENCRYPTION_KEYS contains an invalid Fernet key") from exc
        self._multi = MultiFernet(fernets)

    def encrypt_bytes(self, data: bytes) -> str:
        return self._multi.encrypt(data).decode("ascii")

    def decrypt_bytes(self, token: str) -> bytes:
        try:
            return self._multi.decrypt(token.encode("ascii"))
        except (InvalidToken, UnicodeEncodeError) as exc:
            raise DecryptionError("cannot decrypt value with the configured keys") from exc

    def encrypt(self, plaintext: str) -> str:
        return self.encrypt_bytes(plaintext.encode("utf-8"))

    def decrypt(self, token: str) -> str:
        return self.decrypt_bytes(token).decode("utf-8")

    def rotate(self, token: str) -> str:
        """Re-encrypt `token` with the current primary key."""
        try:
            return self._multi.rotate(token.encode("ascii")).decode("ascii")
        except (InvalidToken, UnicodeEncodeError) as exc:
            raise DecryptionError("cannot rotate value with the configured keys") from exc


@lru_cache(maxsize=1)
def get_crypto() -> Crypto:
    """Process-wide keyring from settings. Call `get_crypto.cache_clear()` after changing keys."""
    return Crypto(get_settings().encryption_key_list)


def encrypt(plaintext: str) -> str:
    return get_crypto().encrypt(plaintext)


def decrypt(token: str) -> str:
    return get_crypto().decrypt(token)


def last4(secret: str) -> str:
    """The only part of a secret that is ever shown back to the user."""
    return secret[-4:] if len(secret) >= 4 else ""


class EncryptedText(TypeDecorator[str]):
    """`str` in Python, Fernet token in a TEXT column."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return get_crypto().encrypt(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return get_crypto().decrypt(value)


class EncryptedJSON(TypeDecorator[Any]):
    """JSON-serialisable value in Python, Fernet token (of the JSON text) in a TEXT column."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return get_crypto().encrypt(json.dumps(value, ensure_ascii=False, separators=(",", ":")))

    def process_result_value(self, value: str | None, dialect: Dialect) -> Any:
        if value is None:
            return None
        return json.loads(get_crypto().decrypt(value))
