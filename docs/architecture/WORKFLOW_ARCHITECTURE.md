# Workflow and Background Job Architecture

## 1. Two layers

| Layer | Technology | Responsibility |
|---|---|---|
| **Job queue** | **Procrastinate** (PostgreSQL-backed, asyncio, MIT) | Reliable delivery of units of work: transactional enqueue, retries, locks, queueing locks, periodic tasks, priorities, cancellation/abort |
| **Workflow engine** | In-house, tables `workflow_runs` / `workflow_steps` | Multi-step business processes: step graph, persistence of step outputs, waiting for humans/events, pause/resume/cancel, inspection |

Why not a heavier engine now (ADR-0005): Temporal gives superior durable execution but adds a cluster (or a paid cloud dependency), a new programming model (deterministic workflow code) and operational knowledge the team does not need for ~10 workflow types with mostly linear steps. Celery/Dramatiq require Redis/RabbitMQ as durable broker and cannot enqueue in the same DB transaction as domain writes (needs a separate outbox). Procrastinate gives transactional enqueue (job row committed with the domain change), so **no outbox relay** is needed and duplicate/lost-message classes of bugs disappear. Redis remains auxiliary.

**Migration path**: workflow definitions are written against an internal `WorkflowDefinition` API (steps as async functions with typed I/O). If workflows grow complex (long-lived sagas, many branches), the engine can be re-implemented on Temporal without changing step code substantially.

## 2. Workflow engine model

```python
class StepSpec(BaseModel):
    key: str
    kind: Literal["task", "agent", "wait_event", "wait_human", "fan_out"]
    handler: str                       # dotted path, async def handler(ctx, inputs) -> Output
    retry: RetryPolicy                 # max_attempts, backoff, retry_on (exception classes)
    timeout_s: int
    queue: QueueName
    next: list[Transition]             # conditional on output fields (pure functions)

class WorkflowDefinition(BaseModel):
    key: str                           # e.g. "campaign_draft"
    version: int
    input_schema: type[BaseModel]
    steps: list[StepSpec]
    concurrency_key: Callable | None   # e.g. one active run per client+kind
```

Execution loop:
1. `start(definition, input, ctx, idempotency_key)` → insert `workflow_runs` (unique idempotency key) + first step row + enqueue `wf.run_step(run_id, step_key, attempt)` in the same transaction.
2. Worker `run_step`: load run under tenant context, check `cancel_requested_at`/`paused`, mark step `running`, execute handler with timeout, persist output, compute next steps, enqueue them — **all state writes + next enqueue in one transaction** after the handler returns.
3. Handlers are **idempotent** relative to their inputs: side effects go through idempotent services (unique keys) so re-execution after a crash is safe.
4. `wait_event` / `wait_human` steps set run `waiting` with a correlation key (e.g., `approval_request_id`); domain event handlers call `workflows.signal(correlation_key, payload)` which resumes the run.
5. Timeouts on waits (e.g., approval 7 days) via a scheduled check job.

Workflow version pinning: running instances keep their `definition_version`; new code must keep handlers for old versions until drained (or migrate explicitly).

## 3. Workflow catalogue (MVP)

| Key | Trigger | Steps (abridged) |
|---|---|---|
| `client_onboarding_analysis` | client created / manual | crawl sources (task, SSRF-safe) → extract text (task) → Business Analyst (agent) → save profile version (task) → notify |
| `brand_profile_draft` | manual | gather assets → agent → save version |
| `strategy_proposal` | manual | gather context → Strategy agent → deterministic checks → save strategy version (draft) |
| `creative_generation` | manual | Creative agent (copy) → format checks → optional image generation fan-out (tasks) → asset finalize → save creative versions |
| `campaign_draft` | manual / from strategy | Campaign agent → create version → validate → Compliance (rules + agent) → status update → wait_human (submit) |
| `campaign_publish` | publish command | preconditions → plan ops → execute ops (ad_ops queue) → wait for all confirmed → activate → apply results |
| `optimization_cycle` | schedule / manual | freshness check → Performance Analyst → Optimization agent → guardrails → branch (recommend / approval wait / execute) → schedule outcome measurement |
| `report_generation` | schedule / manual | aggregate data → Reporting agent narrative → render PDF → store → notify/send |
| `integration_connect` | OAuth callback | discover accounts → capability probe → health check |

## 4. Background jobs (non-workflow, single-step)

| Job | Queue | Schedule | Idempotency / lock |
|---|---|---|---|
| `sync.performance(ad_account, window)` | sync | every 4 h (active campaigns), daily full with lookback | queueing_lock `sync:perf:{ad_account}` |
| `sync.structure_status(ad_account)` | sync | hourly | queueing_lock `sync:struct:{ad_account}` |
| `ad_ops.execute(operation_id)` | ad_ops | on demand | lock `adacct:{ad_account}` + op status check |
| `ad_ops.reconcile_unknown()` | ad_ops | every 5 min | per-op lock |
| `integration.health_check(integration)` | default | daily | queueing_lock |
| `integration.refresh_tokens()` | default | hourly (where applicable) | per-integration lock |
| `notifications.deliver(notification)` | default | on demand | provider message id dedupe |
| `billing.sync_usage()` | default | hourly | idempotent usage records |
| `approvals.expire()` / `workflows.wait_timeouts()` | default | every 15 min | |
| `retention.run(table)` | default | daily (off-peak) | platform job |
| `partitions.ensure_future()` | default | monthly | platform job |
| `audit.verify_chain(org)` | default | weekly | |

Scheduling: Procrastinate periodic tasks run in **every worker** (the database de-duplicates deferrals per periodic id + timestamp; no dedicated `scheduler` process — spike Q-04); per-org fan-out happens in a platform job that **only enqueues** tenant jobs (with `organization_id` in args).

## 5. Retry policies

| Class | Policy |
|---|---|
| Model calls | handled in router; step retry max 2 with 30 s / 2 min backoff |
| Ad platform reads | max 5, exponential 1 min → 30 min, jitter; rate-limit errors rescheduled per provider hints without consuming attempts |
| Ad platform mutations | via ad_operations state machine (OPTIMIZATION_ENGINE.md §5) — never blind retry |
| Email | max 8 over 24 h |
| Deterministic tasks (validation, rendering) | max 2 (bugs should surface, not loop) |

## 6. Dead-letter handling

Procrastinate marks jobs `failed` after max attempts (they remain in the jobs table = dead-letter set). ADPILOT adds:
* `failed_jobs` view + admin UI (platform operators) with filters by task/org; **requeue** and **discard** actions (audited).
* Alert when failure rate per task > threshold or any `ad_ops` job fails.
* Workflow step failures surface to users in the run inspector with retry button where permitted.

## 7. Tenant context in jobs

* `TenantJob` base: args model must include `organization_id` (+ optional `client_id`, `actor`). Middleware binds `TenantContext` and RLS settings before the handler runs; validates organization status (`suspended` orgs: only pause/kill-switch/sync jobs run).
* Job args contain ids only; handlers re-load entities under RLS (wrong org → not found → fail closed + alert).

## 8. Cancellation

* Workflow cancel → `cancel_requested_at`; running step's cancellation token checked at safe points (between model calls/tool calls/ad operations); pending jobs for the run are cancelled (`procrastinate` cancel for `todo` jobs; abort request for `doing`).
* `ad_ops` operations already `sent` are never cancelled mid-flight; the plan stops after the current op.

## 9. Scheduling semantics and time zones

* Cron expressions stored with the **client's timezone** (e.g., optimization after local morning sync, reports Monday 08:00 local). A periodic task evaluates due policies every 5 minutes and enqueues with queueing locks.
* DST: schedules use wall-clock in tz via `zoneinfo`; skipped/duplicated hours handled by the "due since last run" rule.

## 10. Monitoring

* Metrics (OTel → Prometheus-compatible): queue depth per queue, job latency (enqueue→start), duration, failure rate, retries, oldest job age, workflow runs by status, waiting runs by age, ad ops by status (`unknown`/`needs_human` count is a paging alert), sync freshness per account (max age), LLM cost per hour.
* Traces: job span linked to the originating request trace (trace context stored in job args metadata).
* Dashboards: Jobs, Workflows, Ad Operations, Sync Freshness, AI Cost.

## 11. Agent framework and background execution

Gwenflow is not part of the stack (ADR-0006; product owner decision 2026-11-30). Durability, retries and tenant context are owned by this engine; ADK agents run inside individual steps.
