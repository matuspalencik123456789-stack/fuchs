# M1 Implementation Plan — real model providers

* **Status**: **In progress** — steps 1–3 done (2026-12-15) · **Date**: 2026-11-30 · readiness reviewed 2026-12-15 (§9)
* **Builds on**: M0 (verified on AWS staging 2026-12-15; closing step and follow-ups in IMPLEMENTATION_ROADMAP.md §2a), ADR-0006, ADR-0007, ADR-0020, AI_MODEL_ROUTING.md, AI_DATA_HANDLING.md
* **Hard constraint**: no real customer data reaches OpenAI or Gemini until Q-08 is closed. All AI tests use synthetic or controlled test data.

## 1. Goal and scope

Make the M0 agent path work with **real OpenAI and Google Gemini models** behind ADPILOT's router, with
structured outputs, timeouts/retries/fallbacks, token and cost accounting, prompt-injection defences and
an integration/eval suite on controlled data.

| In scope | Out of scope (later milestones) |
|---|---|
| Router provider abstraction v2, OpenAI and Gemini providers, ADK ⇄ provider translation | Product agents (Business Analyst etc.) beyond one reference agent — M1 hardens the platform they run on |
| Structured outputs (provider-native schema + Pydantic validation + one repair turn) | Streaming tokens to the UI (SSE) |
| Timeout, retry (Retry-After aware), circuit breaker, fallback chains | Image generation models (M2) |
| `llm_calls` ledger, price table, per-run budgets, per-org credit reservation | Stripe metering of AI credits (M9) |
| Data-classification gate (ADR-0020), redaction | Customer-data enablement (needs Q-08) |
| Prompt-injection protections for untrusted content | Business-analysis crawling at scale (M1 uses fixtures) |
| AI integration tests + nightly evals on synthetic data | |

## 2. Architecture changes

```mermaid
flowchart LR
  WF["Workflow step"] --> RT["Agent runtime (ADK)\nredaction · classification · budgets"]
  RT --> RL["RouterLlm (ADK BaseLlm)"]
  RL --> R["ModelRouter v2\ngate · route · retry · breaker · fallback · ledger"]
  R --> F["FakeProvider\n(always allowed)"]
  R --> G["GeminiProvider\ngoogle-genai SDK\n(ADK-native types)"]
  R --> O["OpenAIProvider\nopenai SDK\n+ translation layer"]
  R --> LED[("llm_calls\npartitioned ledger")]
  R --> RED[("Redis credit reservations")]
```

* **Provider protocol stays ADK-native** (`LlmRequest` → `LlmResponse`, google-genai types). Gemini needs
  no translation; the OpenAI adapter owns a pure, golden-tested translation layer (§4).
* **Normalised errors**: `RateLimited(retry_after)`, `Timeout`, `ServerError`, `InvalidRequest`,
  `ContextTooLong`, `ContentFiltered`, `AuthError`, `ExternalProcessingNotPermitted`. Only the first three
  are retryable; `ContextTooLong` may fall back to a long-context route; never fall back on `InvalidRequest`
  or `ContentFiltered` (would just repeat the failure elsewhere).
* **Registry**: YAML (`backend/src/adpilot/ai/model_router/registry.yaml`) with tier aliases → concrete
  model ids, prices (USD micros per million tokens, cached-input price), context window, capabilities
  (tools, json_schema, vision), allowed regions. **Concrete model ids are chosen in step 8 from eval
  results — none are hard-coded in this plan.**

## 3. Implementation sequence

Each step ends green on all existing gates (89 backend tests, tenant sweep, E2E) plus its own tests.

| # | Step | Deliverables | Tests / exit criteria | Est. |
|---|---|---|---|---|
| 0 | **Prerequisites** | OpenAI and Google AI/Vertex accounts for *test usage*; keys stored as GitHub secrets in environment `ai-evals` and locally in `.env` (never in staging Secrets Manager until Q-08); budget caps set in provider consoles | Keys work for a synthetic hello-world call | 0.5 d + account lead time |
| 1 | **Data-classification gate + redaction** (ADR-0020) — **done 2026-12-15** (ADR-0020 "Implementation") | `ADP_AI_EXTERNAL_PROVIDERS`, `data_classification` on every call, `organizations.is_test_fixture` + `ai_external_processing_approved` (migration, platform-ops-only setters, audited), redaction module | Unit: each class × setting matrix; redaction property tests; integration: a normal org's agent run is refused with the gate set to `test-data-only`; tenant sweep still green | 2 d |
| 2 | **Router v2** — **done 2026-12-15** (`ai/model_router/{router,errors,breaker,registry}.py`, `registry.yaml`; timeout error is named `ProviderTimeout`; breaker state is per worker process) | Provider protocol v2 with capabilities + normalised errors; jittered exponential retry honouring `Retry-After`; per-(provider, model) circuit breaker; per-call timeout and cancellation (ADK `abort_signal`); fallback chain rules; registry YAML loader with validation | Fault-injection unit tests via FakeProvider (429 with/without Retry-After, timeouts, 5xx bursts → breaker opens/half-opens, no fallback on InvalidRequest) | 3 d |
| 3 | **Usage, cost, budgets** — **done 2026-12-15** (migration 0008, `ai/model_router/budget.py`, `tasks.py`; limits in USD micros, credit conversion is billing work in M9; partitions pre-created for 14 months like `audit_logs`, no maintenance job yet) | `llm_calls` table (monthly partitions, RLS, `platform_ops_all`), cost computed from registry prices, `agent_runs` totals, per-run `TokenBudget`, per-org credit reservation in Redis (Lua atomic reserve/settle) with Postgres as source of truth and nightly reconciliation | Exact integer-micros cost tests; concurrent reservation test (no overspend under 20 parallel calls); schema lint + tenant sweep cover the new table | 3 d |
| 4 | **Gemini provider** | `google-genai` client (Gemini API first; Vertex AI EU endpoint as config option for Q-08); tools, `response_schema`, system instruction, usage metadata (incl. cached tokens) | Contract tests on recorded synthetic responses; live smoke test (`AI_LIVE_TESTS=1`, synthetic data, nightly) | 2 d |
| 5 | **OpenAI provider + ADK translation** — investigation done 2026-12-15: Responses API, stateless (`spikes/openai-api-choice-2026-12-15.md`). Implemented 2026-12-15 without a key: translation (`providers/openai_responses.py`), strict-schema converter (`strict_schema.py`, checked for every agent at worker startup), HTTP provider (`providers/openai_provider.py`), golden + MockTransport tests; live smoke written (`tests/live/`), **not yet run** — needs the step 0 key; spike §6 points 1–4 stay open until then | Translation layer (§4), strict JSON-schema conversion from Pydantic, tool-call id mapping, usage mapping, error mapping. **Investigate first:** which OpenAI API (Responses vs Chat Completions) and which structured-output/tool constraints apply to the chosen models — record findings with links and date | Golden translation tests both directions (text, multi-turn tools, parallel tool calls, structured final answer); schema-conversion tests for every agent output model; live smoke behind flag | 5 d |
| 6 | **Structured outputs end-to-end** | Provider-native schema mode where supported; Pydantic validation; exactly one repair turn with validation errors; semantic-validator hook per agent; `AgentOutputInvalid` surfaced on the step | Invalid-output tests per provider (recorded); repair succeeds once / fails closed on second invalid output | 2 d |
| 7 | **Prompt-injection protections** | Untrusted-content envelope (delimited, typed `UntrustedText`), tool allow-list + argument scope checks (exists) extended to id ownership, output validators (URL allow-list, no instruction-like strings in structured fields, unexpected entity ids), injection corpus | Corpus test: malicious pages/docs never cause tool calls outside allow-list, never change workflow path, outputs stay schema-valid; runs on fake + nightly live | 3 d |
| 8 | **AI integration test suite + evals** | Synthetic fixtures (`backend/tests/fixtures/ai/`: fictional companies, websites, briefs), reference agent ported to real routes, ADK eval sets + pytest harness, nightly `ai-evals.yml` (environment `ai-evals`, cost cap per run), model selection report choosing tier aliases | Eval thresholds recorded; cost per eval run reported; chosen model ids committed to the registry with the eval report | 4 d |
| 9 | **Observability** | OTel spans `llm.call` (provider, model, tokens, cost, latency, retries, fallback) and metrics; CloudWatch alarm on refusal spikes and provider error rate (staging) | Span attributes asserted in tests; no prompt text in spans/logs | 1 d |
| 10 | **Docs + exit review** | ADR-0007 addendum (router v2), AI_MODEL_ROUTING.md updated with actual models/prices (with sources and dates), threat model T5 re-assessed | M1 exit checklist (§6) | 1 d |

**Total ≈ 26 engineering days** (≈ 5–6 weeks for one engineer, ~3 weeks for two working steps 4/5 in parallel). Estimates are planning numbers, not commitments.

## 4. ADK ⇄ OpenAI translation (design)

| ADK / google-genai (`LlmRequest`) | OpenAI request | Notes |
|---|---|---|
| `config.system_instruction` | system / instructions | One system message; ADK may append tool instructions |
| `contents[role=user].parts[text]` | user message text | Untrusted content arrives already wrapped by the runtime |
| `contents[role=model].parts[function_call]` | assistant tool call | Generate stable call ids (`call_<n>`) and keep a per-request id map |
| `contents[role=user].parts[function_response]` | tool result message | Matched by the id map; response dict serialised as JSON |
| `parts[inline_data]` (images) | image input | Only for vision-capable routes; size limits enforced before sending |
| `config.tools[].function_declarations` | function tools | Schema converted to strict JSON schema |
| `config.response_schema` / output schema | structured output (JSON schema) | Pydantic → strict schema (`additionalProperties: false`, all fields required with nullable unions); unsupported constructs fail at startup, not at runtime |
| `config.max_output_tokens`, `temperature` | same | From task class |
| response text / tool calls | `LlmResponse.content.parts` | Final answer text → `Part(text)`; tool calls → `Part(function_call)` |
| usage (input, output, cached) | `usage_metadata` | Cached tokens recorded for cost |

The exact OpenAI field names depend on the API chosen in step 5 (to be verified against current docs, not assumed here).

## 5. Test strategy (M1 additions to TESTING_STRATEGY.md)
* **Default CI never calls real providers** (fake provider + recorded cassettes; cassettes contain synthetic data only and are reviewed).
* **Nightly `ai-evals`** with real providers: synthetic data only, cost cap, results as artifacts; failures open an issue, they do not block PRs.
* **Gate tests** prove a non-fixture org cannot reach an external provider in any environment setting below `customer-data`.
* **Translation golden files** per provider API version; regenerated deliberately on SDK upgrades.

## 6. M1 exit criteria
1. A workflow agent step runs on Gemini and on OpenAI (synthetic data) with validated structured output and a tool call.
2. Fallback demonstrated: primary provider fault-injected → secondary model answers; ledger shows both calls.
3. Cost per call recorded in integer micros; per-org reservation prevents overspend under concurrency.
4. Gate refuses customer-classified calls in every environment (tests), Q-08 still open.
5. Injection corpus passes on fake and live providers.
6. All M0 gates still green (tests, tenant sweep, E2E, image scans, IaC scan).

## 7. Risks
| Risk | Mitigation |
|---|---|
| OpenAI ⇄ ADK translation edge cases (parallel tool calls, schema limits) | Golden tests; restrict agent schemas to the supported subset; fail at startup |
| ADK release cadence breaks `BaseLlm` contract | Pin `google-adk`; upgrade only with the translation and agent test suites green |
| Provider rate limits during nightly evals | Small eval sets, concurrency 2, Retry-After honoured |
| Eval cost creep | Hard budget per run; tokens per case tracked (TESTING_STRATEGY.md §6) |
| Q-08 outcome restricts a provider/region | Router is provider-agnostic; Vertex AI EU option prepared in step 4 |

## 8. Blockers and dependencies
| Blocker | Blocks | Owner |
|---|---|---|
| Provider accounts + test keys (step 0) | Live smoke tests and evals (steps 4–8); development can proceed on cassettes | Founder/Ops |
| **Q-08** legal/data-processing review | Any customer data to models (not M1 development) | CTO + Legal |
| ~~Q-21~~ AWS account + Route 53 zone + GitHub `staging` environment | **resolved 2026-12-15** (account 246152664939, zone `kampely.my`, `staging` environment with reviewer) | — |
| Keycloak production hosting (Q-01 follow-up) | Launch, not M1 | CTO |

## 9. Readiness check (2026-12-15)

**Entry state.** M0 runs on AWS staging. All 14 DoD items have evidence (STAGING_READINESS.md §6–§7).
Staging is torn down between windows (disposable model, §8 there). The bootstrap stack and the
`kampely.my` hosted zone stay.

**Can start now (no owner action, no spend):**
* **Step 1** (data-classification gate + redaction): code and migration only, fake provider.
* **Steps 2–3** (router v2, ledger/budgets): fault injection via FakeProvider.
* **Steps 5–6** translation layer and schema conversion against recorded synthetic fixtures. Step 5
  starts with the documented API investigation (Responses vs Chat Completions). Record the links and
  the date; do not rely on memory.

**Needs the owner (involves real money or accounts):**
| Item | Why the owner | Cheapest path |
|---|---|---|
| Step 0: OpenAI API account + key with a hard monthly cap | Prepaid credit / card on the owner's account | Smallest prepaid top-up; project-scoped key; cap in the console |
| Step 0: Google Gemini API key | Owner's Google account; the paid tier needs billing | Start on the free tier for development smoke tests. Outside the EEA/CH/UK, Google uses unpaid-tier prompts and responses to improve its products, and human reviewers may read them. **From the EEA (the owner is in Slovakia), the paid-service data terms apply to the free tier as well** (Gemini API Additional Terms, effective 2026-03-23, https://aistudio.google.com/docs/terms, read 2026-12-15). Synthetic data only either way (Q-08). Re-check the terms before step 4 |
| GitHub environment `ai-evals` with the two keys as secrets | Repository settings (this session's proxy cannot write them) | Same pattern as `staging`: required reviewer, `main` only |
| Next staging window | `deploy-staging` approval | Closes M0 formally (green run + smoke re-run with PR #16) and can host the first M1 integration check |

**Infra follow-ups to fold into M1 (from staging window 1):**
1. `db_instance_class`: use `db.t4g.small` for windows longer than a few hours. Micro showed swap
   growth (STAGING_READINESS §7, open items).
2. CloudWatch Logs KMS `AccessDenied` noise from exec/flow-log roles: investigate before changing
   any policy.
3. Run `plan-staging` once in CI so the plan role is proven (set `AWS_TERRAFORM_PLAN_ROLE_ARN`).
4. Stalled-job recovery on AWS (worker killed *during* a job). This needs a deliberately slow test
   job; it fits step 2's fault-injection work.
5. Step 9 (observability) needs an OTel collector on staging. None exists yet; OTel is off in staging.

**Unchanged hard constraint:** no real customer data to external models until Q-08 closes. The
gate from step 1 must land before any live provider call outside `ai-evals`.
