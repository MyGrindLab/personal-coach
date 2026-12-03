"""OpenAIClient against an in-memory transport (no sockets): requests, parsing, error mapping."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from openai import AsyncOpenAI
from openai.lib._pydantic import to_strict_json_schema
from pydantic import BaseModel

from app.coach.schemas import LLM_SCHEMAS, ChatReply
from app.llm.base import (
    LLMAuthError,
    LLMNotConfigured,
    LLMQuotaError,
    LLMRefusal,
    LLMUnavailable,
    Msg,
    Purpose,
)
from app.llm.openai_client import OpenAIClient

Handler = Callable[[httpx2.Request], httpx2.Response]


def make_client(handler: Handler, seen: list[httpx2.Request] | None = None) -> OpenAIClient:
    def record(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)

    sdk = AsyncOpenAI(
        api_key="sk-test-secret-1234",
        base_url="https://openai.test/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(record)),
        max_retries=0,
    )
    return OpenAIClient(api_key="sk-test-secret-1234", model="test-model", client=sdk)


def completion(content: str | None, refusal: str | None = None) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 0,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content, "refusal": refusal},
                }
            ],
        },
    )


def error(status: int, code: str | None = None, type_: str = "error") -> Handler:
    def handler(_: httpx2.Request) -> httpx2.Response:
        body = {
            "error": {
                "message": "Incorrect API key provided: sk-tes***1234",
                "type": type_,
                "code": code,
            }
        }
        return httpx2.Response(status, json=body)

    return handler


async def test_structured_sends_strict_schema_and_parses() -> None:
    seen: list[httpx2.Request] = []
    reply = {"reply": "ok", "checkin": None, "plan_change_request": False}
    client = make_client(lambda _: completion(json.dumps(reply)), seen)
    result = await client.structured(
        [Msg("system", "sys"), Msg("user", "hi")], ChatReply, purpose=Purpose.CHAT_REPLY
    )
    assert result == ChatReply(reply="ok", checkin=None, plan_change_request=False)
    body = json.loads(seen[0].content)
    assert body["model"] == "test-model"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True


async def test_text_and_refusal() -> None:
    assert (
        await make_client(lambda _: completion(" hello ")).text([], purpose=Purpose.MORNING)
        == "hello"
    )
    with pytest.raises(LLMRefusal):
        await make_client(lambda _: completion(None, refusal="no")).text(
            [], purpose=Purpose.MORNING
        )
    with pytest.raises(LLMRefusal):
        await make_client(lambda _: completion(None, refusal="no")).structured(
            [], ChatReply, purpose=Purpose.CHAT_REPLY
        )


async def test_structured_invalid_json_is_refusal() -> None:
    client = make_client(lambda _: completion('{"reply": 1}'))
    with pytest.raises(LLMRefusal):
        await client.structured([], ChatReply, purpose=Purpose.CHAT_REPLY)


async def test_image_is_sent_as_data_url() -> None:
    seen: list[httpx2.Request] = []
    client = make_client(lambda _: completion("Diagnosis: ..."), seen)
    text = await client.image_to_text(b"\x89PNG", "image/png", purpose=Purpose.DOC_EXTRACT)
    assert text == "Diagnosis: ..."
    parts = json.loads(seen[0].content)["messages"][0]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (error(401, "invalid_api_key"), LLMAuthError),
        (error(403), LLMAuthError),
        (error(429, "insufficient_quota", "insufficient_quota"), LLMQuotaError),
        (error(429, "rate_limit_exceeded"), LLMUnavailable),
        (error(500), LLMUnavailable),
        (error(503), LLMUnavailable),
        (error(404, "model_not_found"), LLMNotConfigured),
        (error(400), LLMRefusal),
    ],
)
async def test_error_mapping(handler: Handler, expected: type[Exception]) -> None:
    client = make_client(handler)
    with pytest.raises(expected) as info:
        await client.text([Msg("user", "hi")], purpose=Purpose.CHAT_REPLY)
    assert "sk-" not in str(info.value)  # never leaks the (masked) key


async def test_connection_error_is_unavailable() -> None:
    def boom(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    with pytest.raises(LLMUnavailable):
        await make_client(boom).structured([], ChatReply, purpose=Purpose.CHAT_REPLY)


async def test_validate_key_retrieves_model() -> None:
    seen: list[httpx2.Request] = []
    ok = make_client(
        lambda _: httpx2.Response(
            200, json={"id": "test-model", "object": "model", "created": 0, "owned_by": "x"}
        ),
        seen,
    )
    await ok.validate_key()
    assert seen[0].url.path.endswith("/models/test-model")
    with pytest.raises(LLMAuthError):
        await make_client(error(401)).validate_key()


def test_model_required() -> None:
    with pytest.raises(LLMNotConfigured):
        OpenAIClient(api_key="sk", model="")


def _walk(node: Any, path: str = "$") -> None:
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            assert node.get("additionalProperties") is False, path
            assert set(node["required"]) == set(node["properties"]), path
        assert "default" not in node or node["default"] is None, path
        for key, value in node.items():
            _walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _walk(value, f"{path}[{i}]")


@pytest.mark.parametrize("schema", LLM_SCHEMAS, ids=lambda s: s.__name__)
def test_llm_schemas_are_strict_compatible(schema: type[BaseModel]) -> None:
    _walk(to_strict_json_schema(schema))


def test_plan_schema_uses_from_alias() -> None:
    from app.domain.plans.schema import PaceRange

    props = to_strict_json_schema(PaceRange)["properties"]
    assert set(props) == {"from", "to"}
