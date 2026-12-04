"""The only place an `LLMClient` is constructed.

Production builds `app.llm.openai_client.OpenAIClient(api_key=..., model=...)`.
Tests swap the builder with `override(...)` (see the `fake_llm` fixture), so no
test can reach OpenAI. With `APP_ENV=e2e` (and no override) `build` returns a
`FakeLLM`: a key containing `invalid` fails `validate_key`, any other key passes, and
every purpose gets a canned default (`llm/e2e.py`) so bot/worker flows complete.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Credential, CredentialStatus, Provider
from app.llm.base import LLMClient, LLMNotConfigured
from app.llm.fake import FakeLLM
from app.logging import register_secret

LLMBuilder = Callable[[str, str], LLMClient]
"""(api_key, model) -> client"""


def _openai_builder(api_key: str, model: str) -> LLMClient:
    # Imported lazily so the SDK is only loaded by processes that call OpenAI.
    module = importlib.import_module("app.llm.openai_client")
    client: LLMClient = module.OpenAIClient(api_key=api_key, model=model)
    return client


E2E_MODEL = "e2e-fake"


def _e2e_client(api_key: str) -> LLMClient:
    """APP_ENV=e2e: never reach OpenAI. Mirrors the Mini App mocks' magic `invalid` key."""
    from app.llm.e2e import canned_response

    return FakeLLM(key_valid="invalid" not in api_key.lower(), fallback=canned_response)


_builder: LLMBuilder | None = None
"""An active `override`, else None (= the environment's default builder)."""


def resolve_model(model: str | None) -> str:
    """Per-user model (credentials.meta.model) wins over OPENAI_MODEL; no guessed default."""
    resolved = model or get_settings().openai_model
    if not resolved:
        raise LLMNotConfigured("no OpenAI model configured (OPENAI_MODEL or per-user model)")
    return resolved


def build(api_key: str, model: str | None = None) -> LLMClient:
    """A client for an explicit key, e.g. to validate a key before storing it."""
    register_secret(api_key)
    if _builder is not None:
        return _builder(api_key, resolve_model(model))
    if get_settings().is_e2e:
        return _e2e_client(api_key)
    return _openai_builder(api_key, resolve_model(model))


async def for_user(session: AsyncSession, user_id: int) -> LLMClient:
    """A client with the user's own decrypted key. Raises LLMNotConfigured if unusable."""
    credential = await session.get(Credential, (user_id, Provider.OPENAI))
    if credential is None or credential.status is not CredentialStatus.VALID:
        raise LLMNotConfigured("user has no valid OpenAI key")
    model = credential.meta.get("model")
    return build(credential.secret_enc, model if isinstance(model, str) else None)


@contextmanager
def override(builder: LLMBuilder | LLMClient) -> Iterator[None]:
    """Use `builder` (or always return the given client) inside the block."""
    global _builder
    previous = _builder
    if callable(builder):
        _builder = builder
    else:
        client = builder
        _builder = lambda _key, _model: client  # noqa: E731
    try:
        yield
    finally:
        _builder = previous
