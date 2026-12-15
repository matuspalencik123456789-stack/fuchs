# Phase 1 Architectural Quality Review

Review date: 2026-11-30. Method: each checklist question answered against the documents; contradictions found during review are listed with their resolution; issues not yet resolved are stated, not hidden.

## 1. Checklist

| Question | Verdict | Evidence / residual concern |
|---|---|---|
| Are architectural boundaries clear? | **Yes** | 20 modules with ownership, facades, events (BACKEND_ARCHITECTURE.md §2–4). Residual: `workflows/tools` is a concentration point (all agent tools) — acceptable, reviewed as one unit. |
| Are module dependencies consistent? | **Yes, after fix R-3** | Acyclic graph (§3); approvals use subject resolvers; agents do not import domain. Enforced by import-linter in M0. |
| Is multi-tenancy enforced end-to-end? | **Yes** | API (org in path + membership), service (tenant-scoped repos), DB (RLS forced + composite FKs, fail-closed), jobs (`TenantJob`), agents (context-bound tools), storage/caches (org prefixes), CI suite. Residual: client-level scope not in RLS (Q-06). |
| Are advertising provider interfaces realistic? | **Yes, with declared gaps** | Port + capability descriptor + per-version mapping; reflects verified differences (Meta edit/budget limits, Google ops quotas, TikTok async reports). Gaps marked [Investigate] (creative upload details, campaign-type support per API version, TikTok limits). |
| Are API capabilities verified? | **Partially** | Google and Meta verified on official docs 2026-11-30; TikTok endpoints verified via official SDK; TikTok limits/review/regions **not verified** (portal not machine-readable) → mocked, Q-16. |
| Are agent permissions restricted? | **Yes** | Read-only tools only; no mutation tools exist; `before_tool_callback` authz; outputs are proposals; static test that no mutating facade is registered as a tool. |
| Are financial limits deterministic? | **Yes** | Guardrail engine is pure, versioned, property-tested; integer micros; absolute-value ops with CAS; LLM cannot authorise. |
| Are workflows recoverable? | **Yes** | Postgres-persisted steps; transactional enqueue; idempotent handlers; SENT-before-send + reconciliation; dead-letter visibility. Depends on spike Q-04. |
| Are campaign state transitions valid? | **Yes, after fix R-1** | Two state machines (campaign, version) with transition table and guards; diagrams parse-validated. |
| Are database relationships consistent? | **Yes, after fixes R-4, R-5** | Composite FKs, polymorphic approval subjects documented, status enums aligned with state machines. |
| Are security controls sufficient? | **Yes for MVP baseline** | Threat model T1–T22 with mitigations; ASVS L2 target; pentest before GA. Residual medium risks: prompt injection producing bad proposals (T5), insider with approve+publish rights (T4), platform-level access loss due to one tenant's abuse (T17), supply chain (T19). |
| Is the proposed stack maintainable? | **Yes** | One backend language, one datastore (+ Redis auxiliary), one agent framework, managed services; rejected infrastructure documented (ADR-0018). Risk: ADK release cadence (pin, isolate behind port). |
| Is the architecture realistic for an MVP? | **Yes, if sequencing holds** | M0–M9 ≈ 9–10 months for 3–5 engineers; the true critical path is platform approvals (Google brand verification/Basic, Meta Business Verification/App Review/Full tier, TikTok developer access). |
| Are future capabilities anticipated without overengineering? | **Yes** | Extraction paths (facades/events), Temporal migration path, OLAP revisit trigger, multi-region approach, public API, conversion data — all documented as triggers, none built. |

## 2. Contradictions found and resolved

| ID | Contradiction | Resolution |
|---|---|---|
| R-1 | Brief's single lifecycle (DRAFT→…→ACTIVE) cannot represent edits to a live campaign that must keep running while the change awaits approval. | Split into campaign status (required states) and version status (change sets) — CAMPAIGN_LIFECYCLE.md §1–3. |
| R-2 | Invariant "nothing published unless exact content approved by a human" conflicts with "controlled automation" mode. | I-2 restated: human authorisation is either exact-version approval or an approved optimization policy whose bounds the automated change satisfies; spend-reducing pauses always allowed. Optimization changes create versions with `authorization_ref`. |
| R-3 | Publishing flow called "optimization guardrails" from campaigns, which would create a campaigns → optimization → campaigns cycle. | Publish-time spend checks live in `campaigns.validate` (client caps, entitlements, currency); the optimization guardrail engine is only used for optimization actions. SYSTEM_COMPONENTS.md §4.5 updated. |
| R-4 | `ad_operations.status` lacked `needs_human`, and `authorization_kind` lacked kinds for user pauses and kill switches, although the engine and lifecycle used them. | DB enums extended (`needs_human`; `campaign_approval`, `optimization_approval`, `guardrail_decision`, `user_command`, `kill_switch`). |
| R-5 | Billing used `unpaid` status not present in `subscriptions` enum. | Enum extended. |
| R-6 | Overview said the API performs ad account discovery, while security design forbids the API from decrypting tokens. | Discovery moved to workers everywhere; API only exchanges the OAuth code and encrypts. |
| R-7 | Guardrail schema lacked `always_require_approval` referenced by the evaluation algorithm. | Field added to `GuardrailLimits`. |
| R-8 | Brief requires "Google ADK and Gwenflow working together"; verification shows overlapping roles and Gwenflow alpha status. | ADK only; Gwenflow rejected — confirmed by product owner 2026-11-30 (ADR-0006, Q-02 closed). |
| R-9 | Brief lists `conversion_events` entity; storing raw conversion events creates end-customer PII processing not needed for MVP. | Not stored; conversion metrics only; post-MVP with DPIA (Q-09). |
| R-10 | Brief assumes Google Ads developer token access; Google sunset developer tokens on 2026-09-09. | Access modelled on Google Cloud project access levels; onboarding plan updated (feasibility §1.1). |
| R-11 | Brief uses Meta "Standard/Advanced Access" terminology; Meta renamed tiers (Limited/Full; Marketing API Access Tier). | Feasibility report uses current names and the 500-calls/15-days, < 15% error criterion. |

## 3. Unresolved issues (not hidden)

1. ~~**ADK feasibility for our router and structured output with tools** — spike required (Q-03).~~ *Resolved in M0 (2026-11-30): feasible, [spikes/Q-03](spikes/Q-03-adk-router-adapter.md).*
2. ~~**Procrastinate operational semantics** at our usage (locks, abort, periodic HA) — spike required (Q-04).~~ *Resolved in M0 (2026-11-30): sufficient, crash recovery verified, [spikes/Q-04](spikes/Q-04-procrastinate-semantics.md); throughput on staging still to be measured.*
3. **TikTok operating parameters** (rate limits, review, sandbox, regional availability) — unverified (Q-16).
4. **Meta creative upload & special ad category fields; Google per-campaign-type creation support in v26; `validate_only` coverage** — [Investigate] items in feasibility report, to be verified in M4–M6 with real accounts.
5. **Reference tags in entity names** for reconciliation are visible and user-removable; ambiguous reconciliation ends in `needs_human`. Acceptable but imperfect.
6. **Seat counting for client approvers** depends on Q-05 (membership model).
7. **Legal**: retention periods, DPA, AI-content disclosure (Q-07, Q-19).
8. **IdP vendor, cloud provider, billing provider** choices are proposed, not final (Q-01, Q-14, Q-11); all sit behind standard protocols or ports. *Update 2026-11-30: Q-14 closed (AWS eu-central-1, ADR-0013); Q-01 decided for M1 (keep Keycloak), production hosting open; Q-11 open.*
9. **Google Explorer access (2,880 ops/day)** is insufficient beyond a handful of accounts; production rollout requires Basic access (brand verification) — schedule risk.

## 4. Readiness statement

The fundamental architecture (module boundaries, tenancy model, data model, workflow/job model, agent boundaries, provider abstraction, mutation safety, guardrails, security baseline, deployment topology) is defined to a level where Phase 2 can start with M0 without redesign. The open items above are either bounded spikes with defined fallbacks or vendor/legal choices isolated behind ports.
