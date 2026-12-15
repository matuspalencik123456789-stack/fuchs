# ADR-0020: AI data-classification gate in the model router

* **Status**: Accepted. **Enforcement is planned for M1 step 1 and is not implemented yet.** Until then
  the control is structural: no external model provider exists in code (only the fake provider), so
  no data can reach OpenAI/Gemini. Implementing any real provider without this gate is not allowed.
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

## Alternatives considered
* Separate "dev" API keys only: does not prevent customer data from reaching a provider with a dev key.
* Network egress blocking per environment: coarse, and CI evals need egress to providers.
* Prompt-level filtering only: cannot reliably detect customer data.

## Consequences
* + Q-08 is enforced in code and testable (unit + integration tests assert refusals).
* + Turning on customer data later is a reviewed, per-environment config change plus a per-org flag.
* − Test fixtures must be explicitly classified; misclassification of a real org as a fixture is prevented
  by making the fixture flag platform-operator-only and audited.
