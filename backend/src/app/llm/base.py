"""LLM seam (design 5.5). Coach code depends on `LLMClient`, never on the OpenAI SDK.

Structured outputs use Pydantic models as the schema. OpenAI strict mode requires
every field to be present, so optional values are expressed as nullable fields.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class Msg:
    role: Role
    content: str


class Purpose(enum.StrEnum):
    CHAT_REPLY = "chat_reply"
    GOAL_ASSESSMENT = "goal_assessment"
    PLAN_GENERATE = "plan_generate"
    PLAN_ADJUST_DAY = "plan_adjust_day"
    MORNING = "morning"
    REVIEW = "review"
    WEEKLY = "weekly"
    EXERCISE_EXPLAIN = "exercise_explain"
    DOC_EXTRACT = "doc_extract"
    CONSTRAINTS_EXTRACT = "constraints_extract"


class LLMError(Exception):
    """Base class for every LLM failure the coach layer handles."""


class LLMNotConfigured(LLMError):
    """The user has no usable OpenAI key, or no model is configured."""


class LLMAuthError(LLMError):
    """The key was rejected (401/403). The credential gets marked `invalid`."""


class LLMQuotaError(LLMError):
    """The key has no quota / billing is off (429 insufficient_quota)."""


class LLMUnavailable(LLMError):
    """Transient: network, 5xx, timeout, rate limit. Retry later."""


class LLMRefusal(LLMError):
    """The model refused, or returned output that does not match the schema."""


class LLMClient(Protocol):
    async def text(self, messages: list[Msg], *, purpose: Purpose) -> str: ...

    async def structured(self, messages: list[Msg], schema: type[T], *, purpose: Purpose) -> T: ...

    async def image_to_text(self, image: bytes, mime: str, *, purpose: Purpose) -> str: ...

    async def validate_key(self) -> None:
        """Cheap authenticated call. Raises LLMAuthError / LLMQuotaError / LLMUnavailable."""
        ...
