# AI Model Routing

## 1. Goals

* Route each **task class** to the cheapest model that meets its quality bar.
* Provider independence (OpenAI, Google Gemini at launch; others pluggable).
* Exact accounting of tokens and cost per tenant, client, workflow and agent.
* Enforce tenant budgets **before** calls, not after.
* Deterministic operations never use an LLM.

## 2. Architecture

```mermaid
flowchart LR
  A["Agent (ADK)"] -- "BaseLlm adapter" --> R
  S["Non-agent callers<br/>(embeddings, image gen,<br/>classification)"] --> R
  subgraph R["model_router"]
    direction TB
    Q["Quota & budget check<br/>(Redis counters + Postgres ledger)"]
    P["Route resolver<br/>task class → candidates"]
    E["Executor<br/>timeout · retry · circuit breaker"]
    V["Output validator<br/>(schema, size, safety)"]
    L["Usage ledger<br/>(llm_calls, usage_records)"]
    Q --> P --> E --> V --> L
  end
  E --> OAI["OpenAI Responses API<br/>(HTTPS via httpx)"]
  E --> GEM["Google Gen AI SDK<br/>(Gemini API or Vertex AI)"]
  E -. future .-> OTH["Other providers"]
```

* ADK integration: implement an ADK `BaseLlm` subclass (`RouterLlm`) that forwards to `model_router.complete(task=…)`. This keeps ADK's agent loop while our router owns provider choice, accounting and limits. ADK's built-in LiteLLM connector is **not** used, to avoid a second routing/accounting layer. *Validation spike in M0 (Q-03): confirm ADK 2.x supports custom `BaseLlm` with tool calling and structured output.*
* Provider clients: `google-genai` SDK for Gemini; for OpenAI the Responses API over plain HTTPS with `httpx` (changed from the `openai` SDK on 2026-12-15 — translation works on JSON dicts, error mapping is tested with `httpx.MockTransport`, no SDK release churn; see `spikes/openai-api-choice-2026-12-15.md`, addendum). Either way the router owns retries, timeouts and fallback; clients make exactly one request.

## 3. Model registry

Implemented as `backend/src/adpilot/ai/model_router/registry.yaml` + `registry.py` (M1 step 2): strict
schema (unknown keys rejected), validated at worker startup; `ADP_AI_REGISTRY_PATH` overrides the file per
environment. The `model_registry` DB mirror and tenant data-residency filtering are not built yet.

Configuration (YAML in repo, loaded at startup, overridable per environment; DB table `model_registry` mirrors it for admin display):

```yaml
models:
  - id: openai/<reasoning-model>        # concrete model ids pinned in Phase 2
    provider: openai
    capabilities: [text, vision, tools, json_schema]
    context_window: 400000
    price: {input_per_mtok_usd_micros: ..., output_per_mtok_usd_micros: ..., cached_input_per_mtok_usd_micros: ...}
    regions: [us, eu]                    # data residency options
    status: active                       # active | shadow | deprecated
  - id: google/<gemini-pro-model>
    provider: google
    ...
task_classes:
  intent_routing:        {primary: fast_cheap, fallback: [fast_cheap_alt], timeout_s: 10, max_output_tokens: 1000}
  business_analysis:     {primary: long_context_reasoning, fallback: [reasoning_alt], timeout_s: 180}
  strategy:              {primary: strong_reasoning, fallback: [strong_reasoning_alt], timeout_s: 180}
  creative_copy:         {primary: creative_writer, fallback: [creative_writer_alt], timeout_s: 90}
  image_generation:      {primary: image_model, fallback: [image_model_alt], timeout_s: 120}
  campaign_build:        {primary: strong_reasoning_structured, fallback: [...], timeout_s: 180}
  compliance_review:     {primary: strong_reasoning_multimodal, fallback: [...], timeout_s: 120}
  performance_analysis:  {primary: mid_reasoning, fallback: [...], timeout_s: 90}
  optimization_proposal: {primary: mid_reasoning, fallback: [...], timeout_s: 90}
  report_narrative:      {primary: mid_writer, fallback: [...], timeout_s: 90}
  integration_diagnosis: {primary: fast_cheap, fallback: [...], timeout_s: 30}
  embeddings:            {primary: embedding_small, timeout_s: 15}
aliases:                 # tier aliases → concrete model ids (changed without code change)
  fast_cheap: openai/<small-model>
  fast_cheap_alt: google/<flash-model>
  ...
```

Concrete model ids are **not fixed in this document** because they change faster than the architecture; they are pinned per environment in Phase 2 after the eval harness compares candidates. Routing is by **tier alias**, so swapping models is a config change gated by evals.

## 4. Task → capability mapping

| Task | Needs | Tier rationale |
|---|---|---|
| Intent routing, integration diagnosis, classification | Low latency, structured output | Cheapest tier; high volume |
| Business analysis | Long context, document/vision, grounding | Long-context tier (web pages + PDFs) |
| Strategy, campaign build | Multi-constraint reasoning, reliable JSON schema | Strong tier; low volume, high value |
| Creative copy | Fluency in many languages, style control | Mid/strong writer; multiple variants → cost-sensitive |
| Image generation | Image model with brand control | Separate image models; priced per image |
| Compliance review | Multimodal (image + text), policy reasoning | Strong multimodal; recall matters more than cost |
| Performance analysis, optimization proposal | Numeric reasoning over pre-computed tables | Mid tier; numbers pre-computed |
| Report narrative | Writing, multilingual | Mid tier |
| Not LLM at all | Budget math, guardrails, validation, aggregations, char-limit checks, scheduling, currency conversion | Deterministic code |

## 5. Execution policy

Implemented in `backend/src/adpilot/ai/model_router/router.py` (M1 step 2); the error → retry /
fallback / breaker table is in `errors.py`, the breaker in `breaker.py`. Breaker state is per worker
process. A `Retry-After` longer than 20 s goes straight to the fallback instead of waiting.

* **Timeouts**: per task class (above); overall agent deadline in `AgentContext`.
* **Retries**: transient errors (429 with retry-after, 5xx, network) → up to 2 retries with jittered exponential backoff on the same model, honouring `Retry-After`; then **fallback** to next candidate (different provider preferred). Non-transient (400 invalid request, content policy refusal, context length) → no retry; context-length → try the long-context fallback if configured.
* **Circuit breaker** per (provider, model): opens after error rate > 50% over 20 calls in 60 s; half-open probe after 30 s. Open circuit → skip to fallback.
* **Idempotency**: model calls are not side-effecting; agent steps are retried at workflow level only if output not yet applied.
* **Streaming**: used for UI-facing generations (copy variants) via SSE; accounting on completion.
* **Determinism controls**: temperature per task class (0–0.3 for structured tasks; higher for creative); seed where supported; prompts versioned.

## 6. Output validation

1. Provider structured-output / JSON schema mode where available.
2. Pydantic validation (strict types, enums, length limits).
3. Semantic validators per task (sum of budget allocations, numbers present in evidence, URL allow-list, char limits per format).
4. Safety scrub: remove secrets/PII patterns from free-text fields before persistence/logging.
5. One repair attempt with error feedback; then fail.

## 7. Usage, cost and limits

Implemented in M1 step 3 (`ai/model_router/budget.py`, migration 0008): `llm_calls` ledger row per
attempt (append-only for the runtime role), cost in integer USD micros rounded up per call, per-run
`RunBudget` (model calls, tokens), and a per-org **monthly spend limit in USD micros**
(`organizations.ai_monthly_spend_limit_micros_usd`, operator-only; default
`ADP_AI_DEFAULT_MONTHLY_SPEND_LIMIT_MICROS_USD` = 0, so priced models are refused until a limit is set).
Reservations are atomic in Redis (Lua); the nightly `platform.reconcile_ai_spend` task rewrites the
cached spend from the ledger and drops reservations older than 15 minutes. Not built yet: AI credits as a
billing unit and `usage_records` (M9), soft-limit notifications, per-org request-rate limits and global
provider token buckets.

* **Ledger**: each call writes `llm_calls` (tokens in/out/cached, cost in USD micros computed from registry price at call time, latency, status, fallback chain). Cost is attributed to org, client, workflow run, agent run.
* **Credits**: plans grant monthly **AI credits** (an internal unit, e.g., 1 credit = USD 0.01 of model cost × markup factor). `usage_records(meter=ai_credits)` aggregated per period.
* **Pre-flight budget check**: before a call, estimate max cost (`input_tokens_est + max_output_tokens`) and reserve credits in Redis (`org:{id}:credits:reserved`) with Lua atomic check against remaining balance; reconcile reservation with actual cost after the call. Hard stop at 100% (configurable soft-limit notifications at 80%/100%; enterprise overage allowed by contract).
* **Per-tenant rate limits**: concurrent agent runs per org (plan-based), requests/min per org to protect shared provider quotas.
* **Per-run budget**: `TokenBudget` caps runaway loops (max model calls, max tool calls, max tokens).
* **Provider quotas**: global token buckets per provider/model in Redis to stay below organisation-level provider limits; queue backpressure on the `ai` queue.

## 8. Data protection for model calls

* Providers configured with **no training on API data** (default for business API terms — verify per contract, Q-08) and zero/limited retention options where available.
* EU data residency: prefer EU-processing endpoints (e.g., Vertex AI EU regions for Gemini; OpenAI data residency options) for tenants that require it — `regions` in the registry plus a tenant setting `ai_data_residency=eu` restricts candidates.
* Personal data minimisation: agents receive business data, not end-customer personal data; user names replaced with role labels in prompts where not needed.
* Prompts and outputs stored in `agent_runs` with retention limits (180 d).

## 9. Model evaluation lifecycle

1. New model added to registry with `status: shadow`.
2. Offline eval suites run per task class; results stored as CI artefacts.
3. Shadow traffic on sampled production runs (outputs not applied), compared by judges and deterministic checks.
4. Promotion = alias change PR with eval report attached; rollback = revert alias.
5. Deprecation notices from providers tracked in the registry (`status: deprecated`, `sunset_at`) with alerting 60 days before.
