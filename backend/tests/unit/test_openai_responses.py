"""Golden translation tests ADK ⇄ OpenAI Responses (M1_PLAN.md step 5, §4–§5).

Requests are built in the exact shape google-adk 2.15 produces (captured 2026-12-15: no ids on
function calls/responses in the history, tool parameters as `parameters_json_schema` with
defaults, the output schema as the Pydantic class). Response bodies are hand-written from the
Responses API reference and the SDK types listed in the spike — **not recorded** from a live call;
the live smoke test (tests/live/) checks them against the real API once a key exists.

Regenerate the golden files deliberately: `ADP_UPDATE_GOLDENS=1 pytest tests/unit/test_openai_responses.py`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from adpilot.ai.agents.demo_brief import ClientBrief
from adpilot.ai.model_router.errors import ContentFiltered, InvalidRequest, RateLimited, ServerError
from adpilot.ai.model_router.providers.openai_responses import (
    REASONING_SIGNATURE_PREFIX,
    TranslationContext,
    build_request,
    parse_response,
)

GOLDEN = Path(__file__).parents[1] / "fixtures" / "ai" / "openai"
LOOKUP_PARAMS = {  # what ADK generated for `async def lookup(q: str, limit: int = 5, region: str | None = None)`
    "properties": {
        "q": {"title": "Q", "type": "string"},
        "limit": {"default": 5, "title": "Limit", "type": "integer"},
        "region": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Region"},
    },
    "required": ["q"],
    "title": "lookupParams",
    "type": "object",
}


def golden(name: str, value: Any) -> None:
    path = GOLDEN / f"{name}.json"
    rendered = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("ADP_UPDATE_GOLDENS") == "1":
        path.write_text(rendered, encoding="utf-8")
    assert path.exists(), f"missing golden file {path.name}; run with ADP_UPDATE_GOLDENS=1"
    assert rendered == path.read_text(encoding="utf-8"), f"{path.name} differs; review, then regenerate"


def tools() -> list[types.Tool]:
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="get_client_markets", description="Markets where the client advertises."
                ),
                types.FunctionDeclaration(
                    name="lookup", description="Search something.", parameters_json_schema=LOOKUP_PARAMS
                ),
            ]
        )
    ]


def user(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])


def call(name: str, args: dict[str, Any], id: str | None = None) -> types.Part:
    return types.Part(function_call=types.FunctionCall(name=name, args=args, id=id))


def result(name: str, response: dict[str, Any], id: str | None = None) -> types.Part:
    return types.Part(function_response=types.FunctionResponse(name=name, response=response, id=id))


def adk_request(contents: list[types.Content], **config: Any) -> LlmRequest:
    return LlmRequest(
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction='Be brief.\n\nYou are an agent. Your internal name is "demo".', **config
        ),
    )


# --------------------------------------------------------------------------- request direction
def test_request_text_only() -> None:
    body, ctx = build_request("gpt-test", adk_request([user("Hello")], max_output_tokens=256))
    golden("request_text", body)
    assert body["store"] is False and "tools" not in body and ctx.output_source is None


def test_request_multi_turn_parallel_tools_without_adk_ids() -> None:
    contents = [
        user('{"client_name":"Fictional Bakery s.r.o."}'),
        types.Content(role="model", parts=[call("get_client_markets", {}), call("lookup", {"q": "x", "limit": 3})]),
        types.Content(
            role="user", parts=[result("get_client_markets", {"markets": ["SK"]}), result("lookup", {"hits": []})]
        ),
        types.Content(role="model", parts=[call("lookup", {"q": "y"})]),
        types.Content(role="user", parts=[result("lookup", {"hits": ["h1"]})]),
    ]
    body, ctx = build_request("gpt-test", adk_request(contents, tools=tools()))
    golden("request_tools_parallel", body)
    calls = [i for i in body["input"] if i.get("type") == "function_call"]
    outputs = [i for i in body["input"] if i.get("type") == "function_call_output"]
    assert [c["call_id"] for c in calls] == [o["call_id"] for o in outputs] == ["call_1", "call_2", "call_3"]
    assert body["parallel_tool_calls"] is True
    assert set(ctx.tool_sources) == {"get_client_markets", "lookup"}


def test_responses_pair_with_calls_by_name_even_out_of_order() -> None:
    contents = [
        user("go"),
        types.Content(role="model", parts=[call("a", {}), call("b", {})]),
        types.Content(role="user", parts=[result("b", {"r": "b"}), result("a", {"r": "a"})]),
    ]
    body, _ = build_request("m", adk_request(contents))
    outputs = {i["call_id"]: json.loads(i["output"]) for i in body["input"] if i.get("type") == "function_call_output"}
    assert outputs == {"call_1": {"r": "a"}, "call_2": {"r": "b"}}


def test_provider_call_ids_are_kept_when_adk_preserves_them() -> None:
    contents = [
        user("go"),
        types.Content(role="model", parts=[call("a", {}, id="call_abc")]),
        types.Content(role="user", parts=[result("a", {}, id="call_abc")]),
    ]
    body, _ = build_request("m", adk_request(contents))
    assert [i["call_id"] for i in body["input"] if "call_id" in i] == ["call_abc", "call_abc"]


def test_request_structured_final_answer() -> None:
    body, ctx = build_request("gpt-test", adk_request([user("brief please")], response_schema=ClientBrief))
    golden("request_structured", body)
    assert body["text"]["format"]["strict"] is True
    assert ctx.output_source == ClientBrief.model_json_schema()


def test_request_image_input() -> None:
    image = types.Part(inline_data=types.Blob(mime_type="image/png", data=b"\x89PNG-synthetic"))
    content = types.Content(role="user", parts=[types.Part(text="Describe: "), image])
    body, _ = build_request("m", adk_request([content]))
    (item,) = body["input"]
    assert item["role"] == "user"
    assert item["content"][0] == {"type": "input_text", "text": "Describe: "}
    assert item["content"][1]["image_url"].startswith("data:image/png;base64,")


def test_reasoning_request_and_thought_text_never_replayed_as_answer() -> None:
    signature = (
        REASONING_SIGNATURE_PREFIX
        + json.dumps({"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "ENC"}).encode()
    )
    contents = [
        user("go"),
        types.Content(
            role="model",
            parts=[
                types.Part(thought=True, text="private chain", thought_signature=signature),
                types.Part(thought=True, text="a thought without our signature"),
                call("a", {}),
            ],
        ),
        types.Content(role="user", parts=[result("a", {})]),
    ]
    body, _ = build_request("m", adk_request(contents), reasoning=True)
    assert body["include"] == ["reasoning.encrypted_content"]
    assert body["input"][1] == {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "ENC"}
    assert "private chain" not in json.dumps(body) and "without our signature" not in json.dumps(body)


@pytest.mark.parametrize(
    ("request_", "message"),
    [
        (adk_request([types.Content(role="user", parts=[result("a", {})])]), "without a matching call"),
        (
            adk_request([types.Content(role="user", parts=[types.Part(file_data=types.FileData(file_uri="gs://x"))])]),
            "unsupported content part",
        ),
        (adk_request([user("x")], tools=[types.Tool(google_search=types.GoogleSearch())]), "unsupported tool kind"),
        (
            adk_request(
                [
                    types.Content(
                        role="user", parts=[types.Part(inline_data=types.Blob(mime_type="application/pdf", data=b"%"))]
                    )
                ]
            ),
            "unsupported inline data",
        ),
        (
            adk_request(
                [user("x")],
                response_json_schema={
                    "type": "object",
                    "properties": {"m": {"type": "object", "additionalProperties": True}},
                },
            ),
            "output schema",
        ),
        (
            adk_request(
                [user("x")],
                tools=[
                    types.Tool(
                        function_declarations=[
                            types.FunctionDeclaration(
                                name="t",
                                parameters_json_schema={
                                    "type": "object",
                                    "properties": {
                                        "d": {"type": "object", "additionalProperties": {"type": "integer"}}
                                    },
                                },
                            )
                        ]
                    )
                ],
            ),
            "tool t",
        ),
    ],
)
def test_untranslatable_requests_fail_as_invalid_request(request_: LlmRequest, message: str) -> None:
    with pytest.raises(InvalidRequest, match=message):
        build_request("m", request_)


# --------------------------------------------------------------------------- response direction
def usage(input_tokens: int = 100, output_tokens: int = 20, cached: int = 0) -> dict[str, Any]:
    return {
        "input_tokens": input_tokens,
        "input_tokens_details": {"cached_tokens": cached},
        "output_tokens": output_tokens,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": input_tokens + output_tokens,
    }


def message(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def body(output: list[dict[str, Any]], status: str = "completed", **extra: Any) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "model": "gpt-test",
        "status": status,
        "output": output,
        "usage": usage(),
        **extra,
    }


def test_response_text_and_usage() -> None:
    reply = body([message("Hi.")], usage=usage(1200, 80, cached=1024))
    response = parse_response(reply, TranslationContext())
    golden("response_text", response.model_dump(mode="json", exclude_none=True))
    assert response.usage_metadata is not None
    assert response.usage_metadata.prompt_token_count == 1200
    assert response.usage_metadata.cached_content_token_count == 1024
    assert response.usage_metadata.candidates_token_count == 80


def test_response_parallel_tool_calls_drop_synthetic_nulls() -> None:
    _, ctx = build_request("m", adk_request([user("x")], tools=tools()))
    reply = body(
        [
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_A",
                "name": "get_client_markets",
                "arguments": "{}",
                "status": "completed",
            },
            {
                "type": "function_call",
                "id": "fc_2",
                "call_id": "call_B",
                "name": "lookup",
                "arguments": '{"q":"bakeries","limit":null,"region":null}',
                "status": "completed",
            },
        ]
    )
    response = parse_response(reply, ctx)
    golden("response_tools_parallel", response.model_dump(mode="json", exclude_none=True))
    assert response.content is not None and response.content.parts is not None
    calls = [p.function_call for p in response.content.parts if p.function_call]
    assert [(c.id, c.name) for c in calls] == [("call_A", "get_client_markets"), ("call_B", "lookup")]
    assert calls[1].args == {"q": "bakeries", "region": None}  # limit dropped → the tool's default 5 applies


def test_response_structured_answer_validates_after_null_stripping() -> None:
    class Note(ClientBrief):
        priority: int = 3

    _, ctx = build_request("m", adk_request([user("x")], response_schema=Note))
    text = json.dumps({"summary": "s", "focus_markets": ["SK"], "open_questions": [], "priority": None})
    response = parse_response(body([message(text)]), ctx)
    assert response.content is not None and response.content.parts is not None
    note = Note.model_validate_json(response.content.parts[0].text or "")
    assert note.priority == 3


def test_reasoning_item_round_trips_through_a_thought_part() -> None:
    item = {
        "type": "reasoning",
        "id": "rs_9",
        "summary": [{"type": "summary_text", "text": "plan"}],
        "encrypted_content": "ENC9",
    }
    response = parse_response(body([item, message("ok")]), TranslationContext())
    assert response.content is not None and response.content.parts is not None
    thought, answer = response.content.parts
    assert thought.thought is True and thought.text == "plan" and answer.text == "ok"
    replay, _ = build_request("m", adk_request([user("x"), response.content]), reasoning=True)
    assert replay["input"][1] == item
    assert replay["input"][2] == {"role": "assistant", "content": "ok"}


def test_reasoning_without_encrypted_content_is_not_kept() -> None:
    response = parse_response(
        body([{"type": "reasoning", "id": "rs", "summary": []}, message("ok")]), TranslationContext()
    )
    assert response.content is not None and response.content.parts is not None
    assert [p.text for p in response.content.parts] == ["ok"]


def test_truncated_answer_is_returned_with_max_tokens_finish_reason() -> None:
    reply = body([message('{"summary": "cut')], status="incomplete", incomplete_details={"reason": "max_output_tokens"})
    response = parse_response(reply, TranslationContext())
    assert response.finish_reason == types.FinishReason.MAX_TOKENS


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (
            body([{"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "no"}]}]),
            ContentFiltered,
        ),
        (body([], status="incomplete", incomplete_details={"reason": "content_filter"}), ContentFiltered),
        (body([], status="failed", error={"code": "rate_limit_exceeded", "message": "slow down"}), RateLimited),
        (body([], status="failed", error={"code": "invalid_prompt", "message": "bad"}), InvalidRequest),
        (body([], status="failed", error={"code": "server_error", "message": "oops"}), ServerError),
        (body([], status="queued"), ServerError),
        (body([{"type": "function_call", "call_id": "c", "name": "a", "arguments": "{not json"}]), ServerError),
    ],
)
def test_response_errors(reply: dict[str, Any], error: type[Exception]) -> None:
    with pytest.raises(error):
        parse_response(reply, TranslationContext())
