"""`FakeLLM`: canned responses per Purpose, records every call. Used by tests and APP_ENV=e2e."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel

from app.llm.base import LLMAuthError, Msg, Purpose

T = TypeVar("T", bound=BaseModel)

Fallback = Callable[[Purpose, type[BaseModel] | None, Sequence[Msg]], Any]
"""(purpose, schema or None for text, messages) -> a response value, used when nothing is
queued for the purpose (APP_ENV=e2e canned defaults, see `llm.e2e`)."""


@dataclass(frozen=True, slots=True)
class LLMCall:
    method: str  # "text" | "structured" | "image_to_text" | "validate_key"
    purpose: Purpose | None
    messages: tuple[Msg, ...] = ()
    schema: type[BaseModel] | None = None


@dataclass
class FakeLLM:
    """Queue responses with `respond(purpose, *values)`.

    A queued value is consumed per call; the last value for a purpose is sticky so
    a test that sets one response gets it every time. Values may be a str (text /
    image_to_text), a model instance, a dict (validated against the requested
    schema), or an Exception instance (raised). Without a queued value `fallback` is
    asked; without a fallback the call raises LookupError.
    """

    key_valid: bool = True
    fallback: Fallback | None = None
    calls: list[LLMCall] = field(default_factory=list)
    _responses: dict[Purpose, deque[Any]] = field(default_factory=dict)

    def respond(self, purpose: Purpose, *values: Any) -> FakeLLM:
        queue = self._responses.setdefault(purpose, deque())
        queue.extend(values)
        return self

    def respond_many(self, responses: Mapping[Purpose, Any]) -> FakeLLM:
        """One (sticky) response per purpose."""
        for purpose, value in responses.items():
            self.respond(purpose, value)
        return self

    def calls_for(self, purpose: Purpose) -> list[LLMCall]:
        return [call for call in self.calls if call.purpose == purpose]

    def _next(
        self,
        purpose: Purpose,
        schema: type[BaseModel] | None = None,
        messages: Sequence[Msg] = (),
    ) -> Any:
        queue = self._responses.get(purpose)
        if queue:
            value = queue.popleft() if len(queue) > 1 else queue[0]
        elif self.fallback is not None:
            value = self.fallback(purpose, schema, messages)
        else:
            raise LookupError(f"FakeLLM has no canned response for purpose {purpose.value!r}")
        if isinstance(value, BaseException):
            raise value
        return value

    async def text(self, messages: list[Msg], *, purpose: Purpose) -> str:
        self.calls.append(LLMCall("text", purpose, tuple(messages)))
        value = self._next(purpose, None, messages)
        if not isinstance(value, str):
            raise TypeError(f"FakeLLM text response for {purpose.value} must be str")
        return value

    async def structured(self, messages: list[Msg], schema: type[T], *, purpose: Purpose) -> T:
        self.calls.append(LLMCall("structured", purpose, tuple(messages), schema))
        value = self._next(purpose, schema, messages)
        if isinstance(value, schema):
            return value
        if isinstance(value, BaseModel):
            value = value.model_dump()
        return schema.model_validate(value)

    async def image_to_text(self, image: bytes, mime: str, *, purpose: Purpose) -> str:
        self.calls.append(LLMCall("image_to_text", purpose))
        value = self._next(purpose)
        if not isinstance(value, str):
            raise TypeError(f"FakeLLM image_to_text response for {purpose.value} must be str")
        return value

    async def validate_key(self) -> None:
        self.calls.append(LLMCall("validate_key", None))
        if not self.key_valid:
            raise LLMAuthError("invalid api key (fake)")
