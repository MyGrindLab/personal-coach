"""`OpenAIClient`: the production `LLMClient`, built only by `llm/factory.py`.

- Structured outputs: chat completions `parse` with the Pydantic model as `response_format`
  (strict JSON schema), so every LLM-facing schema keeps all fields required (nullable instead
  of optional) and avoids defaults.
- Images: sent as a base64 `data:` URL content part.
- Errors: every SDK exception is mapped to the `app.llm.base` errors. Mapped messages carry
  only the status/code, never the SDK message (OpenAI echoes a masked key in 401 bodies).
"""

from __future__ import annotations

import base64
from typing import TypeVar

import openai
from openai import AsyncOpenAI
from openai.types.chat import (
    ChatCompletionContentPartParam,
    ChatCompletionMessageParam,
)
from pydantic import BaseModel, ValidationError

from app.llm.base import (
    LLMAuthError,
    LLMError,
    LLMNotConfigured,
    LLMQuotaError,
    LLMRefusal,
    LLMUnavailable,
    Msg,
    Purpose,
)

T = TypeVar("T", bound=BaseModel)

DEFAULT_TIMEOUT_S = 90.0
DEFAULT_MAX_RETRIES = 2

_IMAGE_PROMPT = (
    "Transcribe all readable text in this image verbatim, in its original language. Keep "
    "numbers, units, dates, diagnoses, and recommendations exactly as written. If the image "
    "has no text, describe only what is medically or training relevant in two sentences. "
    "Output plain text only."
)


def map_error(exc: Exception) -> LLMError:
    """Translate an OpenAI SDK exception into an `app.llm.base` error (no secrets in the text)."""
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        return LLMAuthError(f"openai rejected the key ({exc.status_code})")
    if isinstance(exc, openai.RateLimitError):
        if exc.code == "insufficient_quota" or exc.type == "insufficient_quota":
            return LLMQuotaError("openai: insufficient_quota")
        return LLMUnavailable("openai: rate limited")
    if isinstance(exc, openai.NotFoundError):
        return LLMNotConfigured("openai: model not found or not available for this key")
    if isinstance(
        exc,
        openai.LengthFinishReasonError
        | openai.ContentFilterFinishReasonError
        | openai.BadRequestError
        | openai.UnprocessableEntityError
        | ValidationError,
    ):
        return LLMRefusal(f"openai: unusable output ({type(exc).__name__})")
    if isinstance(exc, openai.APIConnectionError):  # includes APITimeoutError
        return LLMUnavailable(f"openai: {type(exc).__name__}")
    if isinstance(exc, openai.APIStatusError):
        return LLMUnavailable(f"openai: status {exc.status_code}")
    return LLMUnavailable(f"openai: {type(exc).__name__}")


def _to_param(message: Msg) -> ChatCompletionMessageParam:
    if message.role == "system":
        return {"role": "system", "content": message.content}
    if message.role == "assistant":
        return {"role": "assistant", "content": message.content}
    return {"role": "user", "content": message.content}


class OpenAIClient:
    """`LLMClient` over the official SDK. One instance per user key."""

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        client: AsyncOpenAI | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        if not model:
            raise LLMNotConfigured("no OpenAI model configured")
        self._model = model
        self._client = client or AsyncOpenAI(
            api_key=api_key, timeout=timeout_s, max_retries=max_retries
        )

    @property
    def model(self) -> str:
        return self._model

    async def text(self, messages: list[Msg], *, purpose: Purpose) -> str:
        try:
            completion = await self._client.chat.completions.create(
                model=self._model, messages=[_to_param(m) for m in messages]
            )
        except Exception as exc:
            raise map_error(exc) from exc
        if not completion.choices:
            raise LLMRefusal(f"openai: empty response ({purpose.value})")
        message = completion.choices[0].message
        if message.refusal:
            raise LLMRefusal(f"openai refused ({purpose.value})")
        if not message.content or not message.content.strip():
            raise LLMRefusal(f"openai: empty content ({purpose.value})")
        return message.content.strip()

    async def structured(self, messages: list[Msg], schema: type[T], *, purpose: Purpose) -> T:
        try:
            completion = await self._client.chat.completions.parse(
                model=self._model,
                messages=[_to_param(m) for m in messages],
                response_format=schema,
            )
        except Exception as exc:
            raise map_error(exc) from exc
        if not completion.choices:
            raise LLMRefusal(f"openai: empty response ({purpose.value})")
        message = completion.choices[0].message
        if message.refusal:
            raise LLMRefusal(f"openai refused ({purpose.value})")
        if message.parsed is None:
            raise LLMRefusal(f"openai: no parsed output ({purpose.value})")
        return message.parsed

    async def image_to_text(self, image: bytes, mime: str, *, purpose: Purpose) -> str:
        data_url = f"data:{mime};base64,{base64.b64encode(image).decode('ascii')}"
        parts: list[ChatCompletionContentPartParam] = [
            {"type": "text", "text": _IMAGE_PROMPT},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]
        try:
            completion = await self._client.chat.completions.create(
                model=self._model, messages=[{"role": "user", "content": parts}]
            )
        except Exception as exc:
            raise map_error(exc) from exc
        if not completion.choices:
            raise LLMRefusal(f"openai: empty response ({purpose.value})")
        message = completion.choices[0].message
        if message.refusal:
            raise LLMRefusal(f"openai refused ({purpose.value})")
        return (message.content or "").strip()

    async def validate_key(self) -> None:
        """Retrieve the configured model: checks the key and that the model is reachable.

        Raises LLMAuthError (bad key), LLMQuotaError, LLMNotConfigured (model not available
        for this key), or LLMUnavailable.
        """
        try:
            await self._client.models.retrieve(self._model)
        except Exception as exc:
            raise map_error(exc) from exc
