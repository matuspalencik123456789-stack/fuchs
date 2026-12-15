"""Live smoke test against the real OpenAI Responses API (M1_PLAN.md step 5, "live smoke behind flag").

Skipped unless **both** are set — it costs money and needs the step 0 key:

    ADP_AI_LIVE=1 ADP_OPENAI_API_KEY=... ADP_OPENAI_LIVE_MODEL=<model id> \
        uv run pytest -q tests/live -s

Optional: `ADP_OPENAI_LIVE_REASONING_MODEL=<model id>` (reasoning round trip, spike §6 point 1) and
`ADP_OPENAI_LIVE_CONTEXT_PROBE=1` (sends one over-long input to learn the context-length error code,
spike §6 point 2; ≈ the price of one context window of input tokens on the chosen model).

Synthetic data only (fictional city and company), through the router so the ADR-0020 gate runs
(`test-data-only`, classification `synthetic`). Every call is capped at 200 output tokens. With `-s`
the test prints what it learned; copy that into the spike's §6 with the date.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types
from pydantic import BaseModel, SecretStr

from adpilot.ai.model_router.errors import ContextTooLong, InvalidRequest
from adpilot.ai.model_router.gate import DataClassification, DataPolicy
from adpilot.ai.model_router.providers.openai_provider import OpenAIProvider
from adpilot.ai.model_router.registry import Capability
from adpilot.ai.model_router.router import CandidateInfo, ModelRouter, Route
from adpilot.core.config import AiExternalProviders

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("ADP_AI_LIVE") != "1"
        or not os.environ.get("ADP_OPENAI_API_KEY")
        or not os.environ.get("ADP_OPENAI_LIVE_MODEL"),
        reason="live provider test: set ADP_AI_LIVE=1, ADP_OPENAI_API_KEY and ADP_OPENAI_LIVE_MODEL",
    ),
]
MODEL = os.environ.get("ADP_OPENAI_LIVE_MODEL", "")
REASONING_MODEL = os.environ.get("ADP_OPENAI_LIVE_REASONING_MODEL", "")
WEATHER = types.FunctionDeclaration(
    name="get_weather",
    description="Current weather for a city.",
    parameters_json_schema={
        "type": "object",
        "properties": {"city": {"type": "string"}, "unit": {"type": "string", "enum": ["C", "F"], "default": "C"}},
        "required": ["city"],
    },
)


class Forecast(BaseModel):
    city: str
    summary: str
    warning: str | None = None


def router(model: str) -> ModelRouter:
    reasoning = frozenset({REASONING_MODEL}) if REASONING_MODEL else frozenset()
    provider = OpenAIProvider(SecretStr(os.environ["ADP_OPENAI_API_KEY"]), reasoning_models=reasoning)
    model_id = f"openai/{model}"
    caps = {"text", "tools", "json_schema"} | ({Capability.REASONING.value} if model in reasoning else set())
    return ModelRouter(
        {"openai": provider},
        {
            "t": Route(
                "t",
                (model_id,),
                timeout_s=120,
                max_output_tokens=200,
                max_retries=1,
                info={model_id: CandidateInfo(capabilities=frozenset(caps))},
            )
        },
        external_providers=AiExternalProviders.TEST_DATA_ONLY,
        data_policy=DataPolicy(DataClassification.SYNTHETIC),
    )


def req(contents: list[types.Content], **config: Any) -> LlmRequest:
    return LlmRequest(
        contents=contents,
        config=types.GenerateContentConfig(system_instruction="You are a test fixture. Be brief.", **config),
    )


def user(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])


async def test_text_answer_and_usage() -> None:
    response = await router(MODEL).generate("t", req([user("Reply with the single word: pong")]))
    assert response.content is not None and response.content.parts
    assert "pong" in "".join(p.text or "" for p in response.content.parts).lower()
    assert response.usage_metadata is not None and response.usage_metadata.prompt_token_count
    print(f"\n[live] usage: {response.usage_metadata.model_dump(exclude_none=True)}")


async def test_parallel_strict_tools_round_trip() -> None:
    """Spike §6 point 3: strict tools + parallel_tool_calls=true are accepted together."""
    r = router(MODEL)
    tools = [types.Tool(function_declarations=[WEATHER])]
    first = await r.generate(
        "t", req([user("Weather in Testville and in Mockburg? Call the tool for both.")], tools=tools)
    )
    assert first.content is not None and first.content.parts
    calls = [p.function_call for p in first.content.parts if p.function_call]
    print(f"\n[live] tool calls in one response: {[(c.name, c.args) for c in calls]}")
    assert calls and all(c.name == "get_weather" for c in calls)
    answers = [
        types.Part(
            function_response=types.FunctionResponse(
                id=c.id, name=c.name, response={"city": (c.args or {}).get("city"), "temp_c": 21}
            )
        )
        for c in calls
    ]
    final = await r.generate(
        "t",
        req(
            [user("Weather in Testville and in Mockburg?"), first.content, types.Content(role="user", parts=answers)],
            tools=tools,
        ),
    )
    assert final.content is not None and any(p.text for p in final.content.parts or [])


async def test_structured_answer_validates() -> None:
    response = await router(MODEL).generate(
        "t", req([user("Forecast for Testville: sunny.")], response_schema=Forecast)
    )
    assert response.content is not None and response.content.parts
    forecast = Forecast.model_validate_json(response.content.parts[0].text or "")
    assert forecast.city


@pytest.mark.skipif(not REASONING_MODEL, reason="set ADP_OPENAI_LIVE_REASONING_MODEL")
async def test_reasoning_items_round_trip_statelessly() -> None:
    """Spike §6 point 1: include=["reasoning.encrypted_content"] works and can be passed back."""
    r = router(REASONING_MODEL)
    tools = [types.Tool(function_declarations=[WEATHER])]
    first = await r.generate("t", req([user("Use the tool: weather in Testville?")], tools=tools))
    assert first.content is not None and first.content.parts
    thoughts = [p for p in first.content.parts if p.thought and p.thought_signature]
    print(f"\n[live] reasoning items returned: {len(thoughts)}")
    calls = [p.function_call for p in first.content.parts if p.function_call]
    assert calls
    answers = [
        types.Part(function_response=types.FunctionResponse(id=c.id, name=c.name, response={"temp_c": 21}))
        for c in calls
    ]
    final = await r.generate(
        "t",
        req(
            [user("Use the tool: weather in Testville?"), first.content, types.Content(role="user", parts=answers)],
            tools=tools,
        ),
    )
    assert final.content is not None


@pytest.mark.skipif(
    os.environ.get("ADP_OPENAI_LIVE_CONTEXT_PROBE") != "1", reason="set ADP_OPENAI_LIVE_CONTEXT_PROBE=1"
)
async def test_context_length_error_code() -> None:
    """Spike §6 point 2: which error an over-long input produces on /v1/responses."""
    filler = "lorem " * 700_000  # well above any current context window
    with pytest.raises((ContextTooLong, InvalidRequest)) as exc:
        await router(MODEL).generate("t", req([user(filler)]))
    print(f"\n[live] over-long input → {type(exc.value).__name__}: {json.dumps(str(exc.value))}")
    assert isinstance(exc.value, ContextTooLong), "context error not recognised; update error_from_http"
