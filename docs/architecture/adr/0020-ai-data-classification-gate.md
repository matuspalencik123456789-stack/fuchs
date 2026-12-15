# ADR-0020: AI data-classification gate in the model router

* **Status**: Accepted. **Enforcement implemented in M1 step 1 (2026-12-15)**; see "Implementation" below.
  No real provider exists in code yet (only the fake provider), so no data can reach OpenAI/Gemini.
  Any real provider must declare `external = True` (an undeclared provider is treated as external).
* **Date**: 2026-11-30

## Context
Q-08 (AI provider data-processing terms) is open, but development of real OpenAI and Gemini adapters
must continue. A written rule ("don't send customer data") is not a control; one misconfigured
environment or test would violate it silently.

## Decision
The model router — the only path to any model provider — enforces a data-classification gate:
* Every call carries `data_classification ∈ {synthetic, controlled_test, customer}`, set by the agent
  runtime from the tenant (orgs flagged as test fixtures → `synthetic`/`controlled_test`; all others →
  `customer`). Callers cannot lower it.
* Environment setting `ADP_AI_EXTERNAL_PROVIDERS ∈ {disabled, test-data-only, customer-data}`
  (default `disabled` everywhere). External providers are reachable only when the setting allows the
  call's classification; the fake provider is always allowed.
* `customer-data` additionally requires `organizations.ai_external_processing_approved = true`, settable
  only by platform operators after Q-08 is closed and the agency accepted the AI processing terms.
* Refusals raise `ExternalProcessingNotPermitted` (non-retryable, no fallback to another external model),
  are logged as security events and counted in a metric.
* Redaction (AI_DATA_HANDLING.md §4) runs in the runtime before any external call regardless of class.

## Implementation (M1 step 1)
| Part | Where |
|---|---|
| Setting `ADP_AI_EXTERNAL_PROVIDERS` (default `disabled`) | `core/config.py` (`AiExternalProviders`) |
| Classification, policy, decision | `ai/model_router/gate.py` — fixture org → `controlled_test`, every other org → `customer`; `run_agent(data_classification=...)` can only raise it; no org row → `customer`, not approved |
| Enforcement | `ModelRouter.generate`: before each external candidate; refusal = `ExternalProcessingNotPermitted` (`retryable = False`, route stops, no fallback); `CallRecord.status = "refused"` |
| Security event + metric | log event `security.ai_external_call_refused`; the same JSON line is a CloudWatch EMF metric `ADPILOT/AI` · `AiExternalCallsRefused` by `Environment`, `Reason` |
| Redaction | `ai/redaction.py`, applied by the router to a copy of every request sent to an external provider (so every agent and any future direct caller gets it); a secret match logs `security.secret_in_model_input` (count only) |
| Org flags | `organizations.is_test_fixture`, `ai_external_processing_approved` (migration 0007). A DB trigger allows changes only by members of `adpilot_platform_ops`, requires `app.platform_operator` + `app.change_reason`, and writes a hash-chained `organization.ai_processing_flags_changed` audit entry. Operators use `backend/scripts/set_ai_processing_flags.py` |
| Workflow retries | `RetryPolicy.should_retry` never retries an error with `retryable = False` |
| Tests | `tests/unit/test_ai_gate.py` (full class × setting × approval matrix, router enforcement), `tests/unit/test_redaction.py` (examples + Hypothesis properties), `tests/integration/test_ai_gate.py` (trigger, audit, normal org refused / fixture org admitted and redacted in a real workflow run) |

Not done here: a CloudWatch alarm on `AiExternalCallsRefused` (Terraform, with the next staging window).

## Alternatives considered
* Separate "dev" API keys only: does not prevent customer data from reaching a provider with a dev key.
* Network egress blocking per environment: coarse, and CI evals need egress to providers.
* Prompt-level filtering only: cannot reliably detect customer data.

## Consequences
* + Q-08 is enforced in code and testable (unit + integration tests assert refusals).
* + Turning on customer data later is a reviewed, per-environment config change plus a per-org flag.
* − Test fixtures must be explicitly classified; misclassification of a real org as a fixture is prevented
  by making the fixture flag platform-operator-only and audited.
