"""Deterministic fake model provider for tests, local dev and CI (TESTING_STRATEGY.md §6).

A *script* is a function (model, LlmRequest) -> LlmResponse. Scripts are registered
per model name, so routes can point at e.g. "fake/demo-brief".
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable

from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from adpilot.ai.model_router.errors import ServerError

Script = Callable[[LlmRequest], LlmResponse]


class FakeProvider:
    name = "fake"
    external = False  # in-process and deterministic: always allowed by the ADR-0020 gate

    def __init__(self) -> None:
        self._scripts: dict[str, Script] = {}
        self.failures: dict[str, int] = {}  # model -> number of ServerErrors to inject
        # model -> errors to raise, in order, before the script answers (fault-injection tests)
        self.faults: dict[str, list[BaseException]] = {}
        self.delays: dict[str, float] = {}  # model -> seconds to sleep before answering
        self.calls: list[tuple[str, LlmRequest]] = []

    def register(self, model: str, script: Script) -> None:
        self._scripts[model] = script

    async def generate(self, model: str, request: LlmRequest) -> LlmResponse:
        self.calls.append((model, request))
        delay = self.delays.get(model) or float(os.environ.get("ADP_FAKE_MODEL_DELAY_SECONDS", "0"))
        if delay:
            await asyncio.sleep(delay)
        if self.faults.get(model):
            raise self.faults[model].pop(0)
        if self.failures.get(model, 0) > 0:
            self.failures[model] -= 1
            raise ServerError(f"injected failure for {model}")
        script = self._scripts.get(model)
        if script is None:
            raise ServerError(f"no script for fake model {model}")
        return script(request)


def text_response(text: str, tokens_in: int = 10, tokens_out: int = 10) -> LlmResponse:
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=text)]),
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=tokens_in, candidates_token_count=tokens_out, total_token_count=tokens_in + tokens_out
        ),
        turn_complete=True,
    )


def function_call_response(name: str, args: dict[str, object]) -> LlmResponse:
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))]),
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=5, candidates_token_count=5, total_token_count=10
        ),
    )


def last_function_response(request: LlmRequest) -> types.FunctionResponse | None:
    for content in reversed(request.contents):
        for part in content.parts or []:
            if part.function_response is not None:
                return part.function_response
    return None
