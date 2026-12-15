# AI Data Handling — interim policy until Q-08 is resolved

* **Status**: In force from 2026-11-30 · **Owner**: CTO + Legal · **Related**: OPEN_QUESTIONS Q-08, AI_MODEL_ROUTING.md §8, SECURITY_ARCHITECTURE.md §14

## 1. Rule

**No real customer data is sent to an external AI provider (OpenAI, Google Gemini or any other) until
Q-08 is closed.** "Customer data" means anything originating from an agency, its clients, their websites,
documents, ad accounts or users — including data that looks public (a client's website is still processed
on the agency's behalf).

Until then, AI integration work (provider adapters, routing, structured outputs, evals) uses only:
* **Synthetic data** created for testing (fictional companies, generated copy), stored in the repository
  under `backend/tests/fixtures/ai/` and reviewed like code;
* **Controlled test data** explicitly owned by ADPILOT (e.g. our own marketing site), listed in the fixture index.

Development of adapters and routing is **not** blocked (product owner decision).

## 2. Technical enforcement (implemented in M1 step 1, 2026-12-15 — details in ADR-0020 "Implementation")

| Control | Behaviour |
|---|---|
| `ADP_AI_EXTERNAL_PROVIDERS` (per environment) | `disabled` (default everywhere) → the router only accepts the fake provider. `test-data-only` → real providers allowed **only** for requests marked as test fixtures (CI eval jobs, local runs). `customer-data` → only after Q-08 sign-off, set per environment by a reviewed config change. |
| Request data classification | Every model call carries `data_classification ∈ {synthetic, controlled_test, customer}`; the router refuses `customer` unless the environment allows it. Agent runtime sets it from the workflow's tenant (orgs flagged `is_test_fixture` → test data). |
| Org flags | `organizations.ai_external_processing_approved` (default `false`), settable only by platform operators after the agency has accepted the AI processing terms (DPA annex). `organizations.is_test_fixture` (default `false`), also platform-operator-only. Both enforced by a DB trigger that writes an audit entry; operators use `backend/scripts/set_ai_processing_flags.py`. |
| Secrets | Provider API keys live in Secrets Manager `<env>/ai-providers`, created empty; filled only for environments allowed above. |
| Logging | Prompts/outputs stored in `agent_runs` with retention limits; provider request ids logged; no prompts in application logs. |

## 3. Data categories and purposes (to be confirmed by Legal)

| Category | Examples | Purpose | Personal data? | Minimisation |
|---|---|---|---|---|
| Client business information | offer, USPs, pricing signals, markets | business analysis, strategy | Normally no | Send only fields the agent's input schema requires |
| Website / document text | crawled pages, uploaded briefs | business analysis | Possibly (names, emails, phone numbers on pages) | Redact before sending (§4) |
| Brand & creative content | tone of voice, copy, images | creative generation, compliance review | Possibly (people in images) | Images only to multimodal compliance/creative tasks; no face-identification uses |
| Performance aggregates | spend, clicks, conversions per campaign/day | analysis, optimization proposals, reports | No (aggregates) | Pre-aggregated numbers only, never user-level rows |
| Agency user data | names, emails of agency staff | none — not needed by any agent | Yes | **Never sent**; replaced by role labels |
| End-customer data | conversion events, customer lists | none in MVP | Yes | **Never sent** (not even stored in MVP, DATABASE_ARCHITECTURE.md §2) |

## 4. Redaction rules (applied before any external call, deterministic, unit-tested)
1. Email addresses, phone numbers, IBAN/credit-card-like numbers, street addresses → typed placeholders (`[EMAIL]`, …).
2. URLs reduced to scheme + host + path (query strings dropped — they often carry identifiers).
3. Person names on crawled pages: not reliably detectable → crawled text is limited to marketing pages
   (no `/team`, `/about-us/people`, `/contact` paths) and capped in length.
4. Secrets patterns (API keys, tokens) → removed; a match also raises a security log event.
5. Redaction is applied in code, not in prompts: the model router redacts a copy of every request it sends
   to an external provider (`backend/src/adpilot/ai/redaction.py`), so every agent gets it.
6. Known limits (deterministic rules): addresses are found only with a street-type word and a house number
   (`Hauptstraße 12`, `Hlavná ulica 5`, `12 Main Street`), not `Hlavná 12`; phone numbers need 9–15 digits and
   an international prefix, a leading 0 or a US layout; IBANs are matched by shape. False positives only
   remove context; false negatives are why crawled text stays limited to marketing pages (rule 3).

## 5. Q-08 verification checklist (all items open — evidence to be attached by the owner)

| # | Item | OpenAI (exact API + models) | Google Gemini (Gemini API vs Vertex AI; exact models) |
|---|---|---|---|
| 1 | DPA available and executed; ADPILOT as controller or processor for each data flow | to verify | to verify |
| 2 | GDPR transfer mechanism (EU processing vs DPF/SCCs) | to verify | to verify |
| 3 | EU data residency / in-region processing for the exact endpoints and models used | to verify | to verify |
| 4 | Retention of inputs/outputs (default, zero-data-retention eligibility, abuse monitoring) | to verify | to verify |
| 5 | Training on API data (default and contractual) | to verify | to verify |
| 6 | Sub-processor list and change notification | to verify | to verify |
| 7 | Security attestations (SOC 2 / ISO 27001) | to verify | to verify |
| 8 | Agency-facing terms: DPA annex listing AI sub-processors; opt-out per agency | to draft | to draft |
| 9 | DPIA for AI processing of client data (and later for automated optimization) | to do | to do |
| 10 | Records of processing (Art. 30) updated | to do | to do |

Closing Q-08 requires items 1–7 verified for each provider/model actually routed, 8–10 completed, and the
results recorded here with dates and links to the source documents. Nothing in this table is assumed.
