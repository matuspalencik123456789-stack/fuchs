# Spike: which OpenAI API for the router's OpenAI provider (M1 step 5, investigation)

* **Date**: 2026-12-15 · **Status**: investigation done; implementation not started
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

## Sources

* [M] https://developers.openai.com/api/docs/guides/migrate-to-responses (read 2026-12-15)
* [F] https://developers.openai.com/api/docs/guides/function-calling?api-mode=responses (read 2026-12-15)
* [S] https://developers.openai.com/api/docs/guides/structured-outputs.md (read 2026-12-15)
* https://developers.openai.com/api/reference/resources/responses/methods/create (partially read 2026-12-15)
* SDK type definitions: PyPI `openai==3.69.1` — `openai/types/responses/response_usage.py`,
  `response.py`, `response_status.py`, `response_function_tool_call.py`, `openai/_exceptions.py`,
  `openai/_base_client.py`
