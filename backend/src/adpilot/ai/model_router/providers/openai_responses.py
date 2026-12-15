"""ADK `LlmRequest`/`LlmResponse` ⇄ OpenAI Responses API payloads (M1_PLAN.md step 5, §4).

Pure functions over JSON dicts: no network, no SDK, golden-tested in both directions
(tests/unit/test_openai_responses.py). The API choice and every field used here are documented in
docs/architecture/spikes/openai-api-choice-2026-12-15.md.

Stateless: `store: false`, the whole conversation is sent as `input` on every call.

What ADK actually sends (captured from google-adk 2.15, 2026-12-15): function calls and responses
in the history carry **no ids**, so call ids are generated here (`call_<n>`) and each
`function_response` is paired with the oldest unanswered call of the same name. Tool parameters
arrive as `parameters_json_schema` (Pydantic-style, with defaults and optional fields) and the
output schema as the Pydantic class in `config.response_schema`; both are converted to strict
schemas, and the `null`s strict mode forces for optional fields are removed again from tool
arguments and the final answer (`strict_schema.drop_synthetic_nulls`).

Reasoning items (models with the `reasoning` capability): requested with
`include: ["reasoning.encrypted_content"]` and carried through ADK's history as a thought `Part`
whose `thought_signature` holds the item, so the next stateless turn can pass it back.
"""

from __future__ import annotations

import base64
import json
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import BaseModel

from adpilot.ai.model_router.errors import (
    ContentFiltered,
    InvalidRequest,
    RateLimited,
    ServerError,
)
from adpilot.ai.model_router.strict_schema import (
    SchemaNotSupported,
    drop_synthetic_nulls,
    json_schema_of,
    strip_answer_nulls,
    to_strict,
)

REASONING_SIGNATURE_PREFIX = b"adpilot.openai.reasoning.v1:"
IMAGE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_EMPTY_PARAMETERS: dict[str, Any] = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
_OUTPUT_FORMAT_NAME = "final_answer"  # ^[a-zA-Z0-9_-]{1,64}$


@dataclass(slots=True)
class TranslationContext:
    """What the response mapping needs from the request: source schemas to undo synthetic nulls."""

    tool_sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    output_source: dict[str, Any] | None = None


# --------------------------------------------------------------------------- request
def build_request(
    model: str,
    request: LlmRequest,
    *,
    reasoning: bool = False,
    parallel_tool_calls: bool = True,
) -> tuple[dict[str, Any], TranslationContext]:
    """`LlmRequest` → body for `POST /v1/responses`, plus the context for `parse_response`.

    Raises `InvalidRequest` for anything that cannot be expressed (never retried elsewhere)."""
    config = request.config or types.GenerateContentConfig()
    ctx = TranslationContext()
    body: dict[str, Any] = {"model": model, "store": False}

    instructions = _system_text(config.system_instruction)
    if instructions:
        body["instructions"] = instructions
    body["input"] = _input_items(request.contents)

    tools = _tools(config, ctx)
    if tools:
        body["tools"] = tools
        body["parallel_tool_calls"] = parallel_tool_calls  # explicit: the default is not documented
    output_source = config.response_schema if config.response_schema is not None else config.response_json_schema
    if output_source is not None:
        if not isinstance(output_source, (Mapping, type)) or (
            isinstance(output_source, type) and not issubclass(output_source, BaseModel)
        ):
            raise InvalidRequest(f"unsupported response schema type {type(output_source).__name__}")
        try:
            strict = to_strict(output_source)
        except SchemaNotSupported as exc:
            raise InvalidRequest(f"output schema: {exc}") from exc
        ctx.output_source = json_schema_of(output_source)
        body["text"] = {
            "format": {"type": "json_schema", "name": _OUTPUT_FORMAT_NAME, "schema": strict, "strict": True}
        }
    if config.max_output_tokens is not None:
        body["max_output_tokens"] = config.max_output_tokens
    if config.temperature is not None:
        body["temperature"] = config.temperature
    if config.top_p is not None:
        body["top_p"] = config.top_p
    if reasoning:
        body["include"] = ["reasoning.encrypted_content"]
    return body, ctx


def _system_text(instruction: Any) -> str:
    if instruction is None:
        return ""
    if isinstance(instruction, str):
        return instruction
    if isinstance(instruction, types.Content):
        return "\n\n".join(p.text for p in instruction.parts or [] if p.text)
    if isinstance(instruction, types.Part):
        return instruction.text or ""
    if isinstance(instruction, list):
        return "\n\n".join(_system_text(item) for item in instruction if item is not None)
    raise InvalidRequest(f"unsupported system instruction type {type(instruction).__name__}")


def _input_items(contents: list[types.Content]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    pending: dict[str, deque[str]] = defaultdict(deque)  # tool name → unanswered call ids
    issued: set[str] = set()
    counter = 0

    for content in contents:
        role = "assistant" if content.role == "model" else "user"
        message: list[dict[str, Any]] = []
        for part in content.parts or []:
            if part.function_call is not None:
                _flush(items, role, message)
                call = part.function_call
                if not call.name:
                    raise InvalidRequest("function call without a name")
                counter += 1
                call_id = call.id or f"call_{counter}"
                if call_id in issued:
                    raise InvalidRequest(f"duplicate function call id {call_id!r}")
                issued.add(call_id)
                pending[call.name].append(call_id)
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": call.name,
                        "arguments": json.dumps(call.args or {}, ensure_ascii=False, separators=(",", ":")),
                    }
                )
            elif part.function_response is not None:
                _flush(items, role, message)
                response = part.function_response
                name = response.name or ""
                if response.id and response.id in issued:
                    call_id = response.id
                    if call_id in pending[name]:
                        pending[name].remove(call_id)
                elif pending[name]:
                    call_id = pending[name].popleft()
                else:
                    raise InvalidRequest(f"function response for {name!r} without a matching call")
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": json.dumps(
                            response.response or {}, ensure_ascii=False, separators=(",", ":"), default=str
                        ),
                    }
                )
            elif part.thought:
                reasoning = _reasoning_item(part)
                if reasoning is not None:
                    _flush(items, role, message)
                    items.append(reasoning)
                # Other thought text is never sent back as if the assistant had said it.
            elif part.text is not None:
                message.append({"type": "output_text" if role == "assistant" else "input_text", "text": part.text})
            elif part.inline_data is not None:
                if role != "user":
                    raise InvalidRequest("inline data is only supported in user turns")
                message.append(_image(part.inline_data))
            else:
                kind = next((k for k, v in part.model_dump(exclude_none=True).items() if v not in (None, False)), "?")
                raise InvalidRequest(f"unsupported content part {kind!r}")
        _flush(items, role, message)
    return items


def _flush(items: list[dict[str, Any]], role: str, message: list[dict[str, Any]]) -> None:
    """Close the current message: text-only → one string, with images → a content list."""
    if not message:
        return
    if all(part["type"] in ("input_text", "output_text") for part in message):
        items.append({"role": role, "content": "".join(part["text"] for part in message)})
    else:
        items.append({"role": role, "content": list(message)})
    message.clear()


def _image(blob: types.Blob) -> dict[str, Any]:
    mime = blob.mime_type or ""
    if mime not in IMAGE_MIME_TYPES or blob.data is None:
        raise InvalidRequest(f"unsupported inline data type {mime!r}")
    data = base64.b64encode(blob.data).decode("ascii")
    return {"type": "input_image", "image_url": f"data:{mime};base64,{data}", "detail": "auto"}


def _reasoning_item(part: types.Part) -> dict[str, Any] | None:
    signature = part.thought_signature
    if not signature or not signature.startswith(REASONING_SIGNATURE_PREFIX):
        return None
    item = json.loads(signature[len(REASONING_SIGNATURE_PREFIX) :])
    if not isinstance(item, dict) or item.get("type") != "reasoning":
        raise InvalidRequest("corrupt reasoning item in history")
    return item


def _tools(config: types.GenerateContentConfig, ctx: TranslationContext) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for tool in config.tools or []:
        if not isinstance(tool, types.Tool):
            raise InvalidRequest(f"unsupported tool type {type(tool).__name__}")
        other = [
            k for k, v in tool.model_dump(exclude_none=True).items() if k != "function_declarations" and v is not None
        ]
        if other:
            raise InvalidRequest(f"unsupported tool kind(s): {', '.join(other)}")
        for declaration in tool.function_declarations or []:
            if not declaration.name:
                raise InvalidRequest("function declaration without a name")
            if declaration.parameters_json_schema is not None:
                source = json_schema_of(declaration.parameters_json_schema)
            elif declaration.parameters is not None:
                source = declaration.parameters.json_schema.model_dump(mode="json", exclude_none=True, by_alias=True)
            else:
                source = dict(_EMPTY_PARAMETERS)
            try:
                parameters = to_strict(source)
            except SchemaNotSupported as exc:
                raise InvalidRequest(f"tool {declaration.name}: {exc}") from exc
            ctx.tool_sources[declaration.name] = source
            entry: dict[str, Any] = {"type": "function", "name": declaration.name}
            if declaration.description:
                entry["description"] = declaration.description
            entry["parameters"] = parameters
            entry["strict"] = True
            tools.append(entry)
    return tools


# --------------------------------------------------------------------------- response
def parse_response(body: Mapping[str, Any], ctx: TranslationContext) -> LlmResponse:
    """Body of a successful `POST /v1/responses` → `LlmResponse`.

    Raises `ContentFiltered` for refusals and content-filter stops; a `failed` response is mapped
    like an HTTP error (`error_from_failed_response`)."""
    status = body.get("status")
    if status == "failed":
        raise error_from_failed_response(body.get("error") or {})
    finish_reason = types.FinishReason.STOP
    if status == "incomplete":
        reason = (body.get("incomplete_details") or {}).get("reason")
        if reason == "content_filter":
            raise ContentFiltered("the provider stopped the answer (content_filter)")
        # Truncated: returned as is; the agent runtime rejects the partial answer (not retried here).
        finish_reason = types.FinishReason.MAX_TOKENS if reason == "max_output_tokens" else types.FinishReason.OTHER
    elif status != "completed":
        raise ServerError(f"unexpected response status {status!r}")

    parts: list[types.Part] = []
    for item in body.get("output") or []:
        kind = item.get("type")
        if kind == "message":
            for content in item.get("content") or []:
                if content.get("type") == "refusal":
                    raise ContentFiltered("the model refused to answer")
                if content.get("type") == "output_text":
                    text = content.get("text") or ""
                    if ctx.output_source is not None:
                        text = strip_answer_nulls(text, ctx.output_source)
                    parts.append(types.Part(text=text))
        elif kind == "function_call":
            parts.append(_function_call_part(item, ctx))
        elif kind == "reasoning" and item.get("encrypted_content"):
            summary = "".join(s.get("text", "") for s in item.get("summary") or [] if isinstance(s, dict))
            kept = {k: item[k] for k in ("type", "id", "summary", "encrypted_content") if k in item}
            parts.append(
                types.Part(
                    thought=True,
                    text=summary or None,
                    thought_signature=REASONING_SIGNATURE_PREFIX
                    + json.dumps(kept, ensure_ascii=False, separators=(",", ":")).encode(),
                )
            )
        # Other item types (hosted tools) are never requested, so they are ignored.

    usage = body.get("usage") or {}
    details = usage.get("input_tokens_details") or {}
    usage_metadata = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=int(usage.get("input_tokens") or 0),
        candidates_token_count=int(usage.get("output_tokens") or 0),  # includes reasoning tokens (billed)
        cached_content_token_count=int(details.get("cached_tokens") or 0),
        total_token_count=int(usage.get("total_tokens") or 0),
    )
    return LlmResponse(
        content=types.Content(role="model", parts=parts),
        usage_metadata=usage_metadata,
        finish_reason=finish_reason,
        model_version=body.get("model"),
        turn_complete=True,
    )


def _function_call_part(item: Mapping[str, Any], ctx: TranslationContext) -> types.Part:
    name = item.get("name") or ""
    try:
        args = json.loads(item.get("arguments") or "{}")
    except json.JSONDecodeError as exc:
        # Strict mode should make this impossible; a resample may succeed.
        raise ServerError(f"tool call {name!r} with arguments that are not JSON") from exc
    if not isinstance(args, dict):
        raise ServerError(f"tool call {name!r} with non-object arguments")
    source = ctx.tool_sources.get(name)
    if source is not None:
        args = drop_synthetic_nulls(args, source)
    return types.Part(function_call=types.FunctionCall(id=item.get("call_id"), name=name, args=args))


def error_from_failed_response(error: Mapping[str, Any]) -> Exception:
    """`status: failed` → router error. Codes beyond these three are not documented in the
    sources read (spike §6); unknown codes are treated as a provider-side failure."""
    code = str(error.get("code") or "")
    message = f"{code}: {str(error.get('message') or '')[:200]}"
    if code == "rate_limit_exceeded":
        return RateLimited(message)
    if code == "invalid_prompt":
        return InvalidRequest(message)
    return ServerError(message)
