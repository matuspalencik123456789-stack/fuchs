"""OpenAI provider over HTTP (httpx.MockTransport): request shape, error mapping, router path.

No network: every response is a hand-written body (see test_openai_responses.py for provenance).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types
from pydantic import SecretStr

from adpilot.ai.model_router.errors import (
    AuthError,
    ContextTooLong,
    ExternalProcessingNotPermitted,
    InvalidRequest,
    ModelError,
    ProviderTimeout,
    RateLimited,
    ServerError,
)
from adpilot.ai.model_router.gate import DataClassification, DataPolicy
from adpilot.ai.model_router.providers.openai_provider import OpenAIProvider, retry_after_seconds
from adpilot.ai.model_router.router import CandidateInfo, ModelRouter, Route
from adpilot.ai.redaction import redact_text
from adpilot.core.config import AiExternalProviders

KEY = "sk-test-" + "0" * 24  # fake; assembled so it is obviously not a real key
OK_BODY = {
    "id": "resp_1",
    "object": "response",
    "model": "gpt-test",
    "status": "completed",
    "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Hi."}]}],
    "usage": {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15, "input_tokens_details": {"cached_tokens": 0}},
}


def provider(handler: Callable[[httpx.Request], httpx.Response], **kwargs: Any) -> OpenAIProvider:
    return OpenAIProvider(SecretStr(KEY), transport=httpx.MockTransport(handler), **kwargs)


def request(text: str = "Hello") -> LlmRequest:
    return LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text=text)])])


def error(
    status: int, code: str | None = None, message: str = "", headers: dict[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "type": "x", "code": code}}, headers=headers)


async def test_posts_stateless_request_with_bearer_key() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=OK_BODY)

    response = await provider(handler).generate("gpt-test", request())
    (req,) = seen
    assert (req.method, str(req.url)) == ("POST", "https://api.openai.com/v1/responses")
    assert req.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(req.content)
    assert body["model"] == "gpt-test" and body["store"] is False and "include" not in body
    assert response.content is not None and response.content.parts is not None
    assert response.content.parts[0].text == "Hi."


async def test_reasoning_models_request_encrypted_reasoning() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json=OK_BODY)

    p = provider(handler, reasoning_models=frozenset({"gpt-reasoning"}))
    await p.generate("gpt-reasoning", request())
    await p.generate("gpt-test", request())
    assert bodies[0]["include"] == ["reasoning.encrypted_content"] and "include" not in bodies[1]


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (error(429, "rate_limit_exceeded", headers={"retry-after-ms": "1500"}), RateLimited),
        (error(429, "insufficient_quota", "You exceeded your current quota"), AuthError),
        (error(401, "invalid_api_key"), AuthError),
        (error(403, "unsupported_country_region_territory"), AuthError),
        (error(400, "context_length_exceeded", "Input exceeds the context window"), ContextTooLong),
        (error(400, None, "This model's maximum context length is 128000 tokens."), ContextTooLong),
        (error(400, "invalid_json_schema", "Invalid schema for response_format"), InvalidRequest),
        (error(404, "model_not_found"), InvalidRequest),
        (error(422, None), InvalidRequest),
        (error(408, None), ProviderTimeout),
        (error(500, "server_error"), ServerError),
        (error(503, None, "overloaded"), ServerError),
        (httpx.Response(502, text="<html>bad gateway</html>"), ServerError),
    ],
)
async def test_http_errors_map_to_router_errors(response: httpx.Response, expected: type[ModelError]) -> None:
    with pytest.raises(expected) as exc:
        await provider(lambda _: response).generate("gpt-test", request())
    assert KEY not in str(exc.value)
    if isinstance(exc.value, RateLimited):
        assert exc.value.retry_after == 1.5


@pytest.mark.parametrize(
    ("raised", "expected"),
    [(httpx.ReadTimeout("slow"), ProviderTimeout), (httpx.ConnectError("refused"), ServerError)],
)
async def test_transport_failures(raised: Exception, expected: type[ModelError]) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise raised

    with pytest.raises(expected):
        await provider(handler).generate("gpt-test", request())


def test_retry_after_header_forms() -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    later = format_datetime(now + timedelta(seconds=30), usegmt=True)
    assert retry_after_seconds({"retry-after-ms": "250"}) == 0.25
    assert retry_after_seconds({"retry-after": "7"}) == 7.0
    assert retry_after_seconds({"retry-after": later}, now=now.timestamp()) == 30.0
    assert retry_after_seconds({"retry-after": "soon"}) is None
    assert retry_after_seconds({}) is None


# --------------------------------------------------------------------------- through the router
def routed(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    setting: AiExternalProviders = AiExternalProviders.TEST_DATA_ONLY,
    classification: DataClassification = DataClassification.SYNTHETIC,
    sleeps: list[float] | None = None,
) -> ModelRouter:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return ModelRouter(
        {"openai": provider(handler)},
        {"t": Route("t", ("openai/gpt-test",), info={"openai/gpt-test": CandidateInfo(max_output_tokens=1000)})},
        external_providers=setting,
        data_policy=DataPolicy(classification),
        sleep=sleep,
    )


async def test_gate_refusal_sends_nothing_over_the_wire() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=OK_BODY)

    for setting, classification in (
        (AiExternalProviders.DISABLED, DataClassification.SYNTHETIC),
        (AiExternalProviders.TEST_DATA_ONLY, DataClassification.CUSTOMER),
    ):
        with pytest.raises(ExternalProcessingNotPermitted):
            await routed(handler, setting=setting, classification=classification).generate("t", request())
    assert seen == []


async def test_wire_body_is_redacted_and_output_capped() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json=OK_BODY)

    original = request("Write to ada.lovelace@example.com about the brief.")
    await routed(handler).generate("t", original)
    (body,) = bodies
    assert "ada.lovelace@example.com" not in json.dumps(body)
    assert body["input"][0]["content"] == redact_text("Write to ada.lovelace@example.com about the brief.").text
    # The router's spend reservation assumes this cap; it must reach the provider (step 3 gap).
    assert body["max_output_tokens"] == 1000
    assert original.contents[0].parts[0].text == "Write to ada.lovelace@example.com about the brief."  # type: ignore[index]


async def test_rate_limit_is_retried_after_the_providers_delay() -> None:
    replies = [error(429, "rate_limit_exceeded", headers={"retry-after": "2"}), httpx.Response(200, json=OK_BODY)]
    sleeps: list[float] = []
    response = await routed(lambda _: replies.pop(0), sleeps=sleeps).generate("t", request())
    assert response.content is not None and replies == []
    assert len(sleeps) == 1 and sleeps[0] >= 2.0
