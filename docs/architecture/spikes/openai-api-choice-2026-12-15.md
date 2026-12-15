# Spike: which OpenAI API for the router's OpenAI provider (M1 step 5, investigation)

* **Date**: 2026-12-15 · **Status**: investigation done; implemented the same day without a key (§7); live smoke not run yet
* **Question** (M1_PLAN.md step 5): Responses API or Chat Completions, and which structured-output and
  tool constraints apply? Record findings with links and date; do not rely on memory.
* **Sources**: official docs pages read on 2026-12-15 (links below) and the type definitions of the
  official Python SDK `openai==3.69.1` (wheel from PyPI, read as text, not installed). Anything that
  was **not** confirmed is listed as such in §6.

## 1. Decision

Use the **Responses API** (`POST /v1/responses`), **stateless**: `store: false`, the full conversation
sent as `input` on every turn, no `previous_response_id`.

* OpenAI: *"While Chat Completions remains supported, Responses is recommended for all new projects."*
  ([migrate-to-responses](https://developers.openai.com/api/docs/guides/migrate-to-responses)). The same
  page states that some current models require the Responses API for tool calling.
* `store: false` because *"Responses are stored for at least 30 days by default"* (same page). Storing
  prompts at the provider contradicts AI_DATA_HANDLING.md minimisation, and stateful chaining would also
  bill all previous input tokens again (same page). ADK already holds the conversation, so statelessness
  costs nothing.
* SDK client created with `max_retries=0`: the router owns retries, backoff and fallback (step 2). The
  SDK parses `retry-after-ms` / `retry-after` itself (`_base_client.py`), so the provider adapter reads
  the same headers from the error response to fill `RateLimited.retry_after`.

## 2. Request mapping (ADK `LlmRequest` → Responses)

| ADK / google-genai | Responses request | Source |
|---|---|---|
| `config.system_instruction` | `instructions` (top level) | [M] |
| `contents` (user/model turns) | `input`: list of items; messages `{role, content}` | [M] |
| model `Part(function_call)` from an earlier turn | `input` item `{"type": "function_call", "call_id", "name", "arguments"}` (arguments = JSON **string**) | [F], SDK `ResponseFunctionToolCall` |
| `Part(function_response)` | `input` item `{"type": "function_call_output", "call_id", "output"}` (output a string, e.g. `json.dumps`) | [F] |
| `config.tools` (function declarations) | `tools: [{"type": "function", "name", "description", "parameters", "strict": true}]` | [F] |
| `config.response_schema` | `text.format = {"type": "json_schema", "name", "schema", "strict": true}` | [S] |
| `config.max_output_tokens` | `max_output_tokens` (top level; shown in [S] examples) | [S] |

* **Tool-call ids**: google-genai `FunctionCall.id` ↔ OpenAI `call_id`. When ADK supplies no id, the
  adapter must generate a stable one and keep the mapping for the matching `function_response`.
* **Reasoning items**: *"any reasoning items returned in model responses with tool calls must also be
  passed back with tool call outputs"* ([F]). With `store: false` they have to be carried in ADK's
  history (see §6, open point 1).

## 3. Response mapping (Responses → ADK `LlmResponse`)

| Responses `output` / fields | ADK | Source |
|---|---|---|
| item `{"type": "message", "content": [{"type": "output_text", "text"}]}` | `Part(text)` | [M] |
| item `{"type": "function_call", "call_id", "name", "arguments"}` (zero, one or several per response) | one `Part(function_call)` each, `args = json.loads(arguments)`, `id = call_id` | [F], SDK |
| content `{"type": "refusal", "refusal"}` | raise `ContentFiltered` (never parse as output) | [S] |
| `status`: `completed`, `failed`, `in_progress`, `cancelled`, `queued`, `incomplete` | `completed` → answer; `incomplete` → see below | SDK `ResponseStatus` |
| `incomplete_details.reason`: `max_output_tokens`, `max_messages`, `content_filter`, `steered`, `reasoning_deadline_exceeded` | `content_filter` → `ContentFiltered`; `max_output_tokens` → truncated output → `AgentOutputInvalid` at the runtime (not retried on another model) | SDK `Response` |
| `usage.input_tokens` | `usage_metadata.prompt_token_count` | SDK `ResponseUsage` |
| `usage.output_tokens` (includes `output_tokens_details.reasoning_tokens`) | `candidates_token_count` | SDK |
| `usage.input_tokens_details.cached_tokens` | `cached_content_token_count` (billed at the cached price, step 3) | SDK |
| `usage.input_tokens_details.cache_write_tokens` | not mapped yet; check pricing in step 8 | SDK |

## 4. Error mapping (SDK exception → router error, step 2 table)

| SDK (`openai._exceptions`) | HTTP | Router error |
|---|---|---|
| `RateLimitError` | 429 | `RateLimited(retry_after)` from `retry-after-ms` / `retry-after` |
| `APITimeoutError` | — | `ProviderTimeout` |
| `APIConnectionError`, `InternalServerError` | —, ≥500 | `ServerError` |
| `AuthenticationError`, `PermissionDeniedError` | 401, 403 | `AuthError` |
| `BadRequestError` with a context-length code | 400 | `ContextTooLong` (exact code: §6, open point 2) |
| other `BadRequestError`, `UnprocessableEntityError`, `NotFoundError`, `ConflictError` | 400, 422, 404, 409 | `InvalidRequest` |

## 5. Strict JSON schema constraints (tools and `text.format`)

From [S] and [F] (partly from summaries; re-check against [S] when implementing):

* Root is an **object**; a union (`anyOf`) may be nested but **not** be the root.
* Every object: `additionalProperties: false`; **every** property listed in `required`. Optional
  values are expressed as a union with `null` and stay required.
* Supported: string, number, boolean, integer, object, array, enum, anyOf; `$defs` + `$ref`, recursion
  via `#`. String `minLength`/`maxLength`/`pattern`/`format`; number `minimum`/`maximum`/
  `exclusiveMinimum`/`exclusiveMaximum`/`multipleOf`; array `minItems`/`maxItems`.
* Not supported: `allOf`, `not`, `if`/`then`/`else`, `dependentRequired`, `dependentSchemas`
  (and per the forum/older guide also `unevaluated*`, `propertyNames`, `min/maxProperties`, `contains`,
  `uniqueItems`).
* Limits: ≤ 5000 object properties in total, ≤ 10 levels of nesting, ≤ 120,000 characters of names,
  definitions, enum and const values, ≤ 1000 enum values in total, and a string enum with more than 250
  values ≤ 15,000 characters.

**Consequence for step 5/6**: the Pydantic → strict-schema converter (pure function, golden-tested)
must make every field required (Pydantic defaults → `T | None` + runtime default), set
`additionalProperties: false` everywhere, inline or `$defs` nested models, and **fail at startup** for
agent output models using an unsupported construct (e.g. `allOf` from Pydantic inheritance with
constraints) or exceeding the limits. This is already the plan's §7 mitigation.

## 6. Not confirmed — verify before or during implementation

1. Stateless reasoning: with `store: false`, reasoning items must presumably be requested with
   `include: ["reasoning.encrypted_content"]` and passed back. The pages read mention
   `encrypted_content` on reasoning items, but the `include` value was not confirmed. Verify with one
   live synthetic call (needs the step 0 key).
2. The exact error `code` for an over-long context on `/v1/responses` (the SDK lists
   `context_length_exceeded` only for a beta session type). Verify with one live call. Until then, map
   any 400 whose message mentions the context window to `ContextTooLong` and keep the raw code in the
   ledger's `error_type`.
3. Whether strict function tools and parallel tool calls combine without restrictions for base models
   (only a fine-tuned-model restriction was found).
4. Default of `parallel_tool_calls` (not stated). Set it explicitly per agent instead of relying on it.

## 7. Implementation addendum (2026-12-15)

Code: `backend/src/adpilot/ai/model_router/providers/openai_responses.py` (pure translation),
`providers/openai_provider.py` (HTTP), `strict_schema.py` (converter). Tests:
`tests/unit/test_openai_responses.py` (golden files in `tests/fixtures/ai/openai/`),
`test_openai_provider.py`, `test_strict_schema.py`; `tests/live/test_openai_live.py` (skipped without a key).

**Change to §1: `httpx` instead of the `openai` SDK.** The translation works on JSON dicts anyway,
`httpx` is already a dependency, the error mapping is tested by HTTP status with `httpx.MockTransport`,
and the SDK published 12 releases between 2026-11-26 and 2026-12-14 (PyPI), each a pin to review.
The SDK's only remaining benefit here is typed models, which the golden tests replace. Reversible:
only `openai_provider.py` talks HTTP.

**What ADK 2.15 actually sends** (captured locally with a recording `BaseLlm`, not assumed):
* function calls/responses in the history have **no ids** when ADK generated them itself (it strips
  its own `adk-…` ids); ids the provider returned are kept. The adapter therefore generates `call_<n>`
  and pairs each `function_response` with the oldest unanswered call of the same name.
* tool parameters arrive as `parameters_json_schema` (Pydantic style: `title`, `default`, optional
  fields); the output schema as the Pydantic class in `config.response_schema`.

**Optional fields under strict mode.** Every property becomes required; a non-required property that
does not accept null becomes nullable. The `null`s the model then sends for those keys are removed
again (tool arguments and final answer) so the tool's / model's default applies — verified end to end
through ADK: `lookup(q, limit=5)` received `limit=5` after the model sent `"limit": null`.

**Converter relaxations** (Pydantic re-validates the answer): `title`/`default`/`examples` dropped;
string formats outside the documented list (`date-time, time, date, duration, email, hostname, ipv4,
ipv6, uuid`, re-read 2026-12-15) dropped (e.g. Pydantic's `uri`); `oneOf` → `anyOf`, `discriminator`
dropped; a `$ref` with sibling keywords is inlined one level (the guide documents bare `$ref` only).
Everything else outside the allow-list fails closed (`SchemaNotSupported`), at worker startup for
agent output models.

**Reasoning items (§6 point 1, still unconfirmed live).** Carried through ADK's history as a thought
`Part` whose `thought_signature` holds the item (`adpilot.openai.reasoning.v1:` + JSON); verified
locally that ADK keeps such a part and the next request passes the item back before its function
call. Thought text without that signature is never sent back.

**Error mapping additions to §4:** 429 with code `insufficient_quota` → `AuthError` (billing; waiting
does not help, another provider might); 408 → `ProviderTimeout`; a 400 whose code is
`context_length_exceeded` **or** whose message mentions the context length/window → `ContextTooLong`
(§6 point 2 until verified); `status: failed` with `rate_limit_exceeded` → `RateLimited`,
`invalid_prompt` → `InvalidRequest`, anything else → `ServerError`; `incomplete` with
`max_output_tokens` → the partial answer with `finish_reason=MAX_TOKENS` (the runtime rejects it).

**Router fix found while wiring (step 3 gap).** The spend reservation assumed
`route.max_output_tokens or model.max_output_tokens or 4096` output tokens, but the request carried
`max_output_tokens` only when the route set one, so a real provider could bill more than was reserved.
The router now sends the same cap it reserves for (`router._cap_output`).

**Still open:** §6 points 1–4. `tests/live/test_openai_live.py` is written to answer 1–3 (and 2 with
`ADP_OPENAI_LIVE_CONTEXT_PROBE=1`); run it once the step 0 key exists and record the results here.

## Sources

* [M] https://developers.openai.com/api/docs/guides/migrate-to-responses (read 2026-12-15)
* [F] https://developers.openai.com/api/docs/guides/function-calling?api-mode=responses (read 2026-12-15)
* [S] https://developers.openai.com/api/docs/guides/structured-outputs.md (read 2026-12-15)
* https://developers.openai.com/api/reference/resources/responses/methods/create (partially read 2026-12-15)
* SDK type definitions: PyPI `openai==3.69.1` — `openai/types/responses/response_usage.py`,
  `response.py`, `response_status.py`, `response_function_tool_call.py`, `openai/_exceptions.py`,
  `openai/_base_client.py`
