# Load test — workflow engine on Procrastinate/PostgreSQL

* **Date**: 2026-11-30 · **Script**: `backend/scripts/loadtest_queue.py` · **Status**: M0 baseline (not a capacity certification)

## What was measured
The full production code path for every step: transactional enqueue → Procrastinate delivery to separate worker **processes** → tenant context binding (`tenant_task`, org-active check under RLS) → Tx A (claim step) → handler → Tx B (record result, audit where applicable, enqueue next step in the same transaction). Synthetic 3-step workflow; each step sleeps 20 ms to stand in for I/O. Runs spread across 20 tenants. No AI or external calls.

## Environment (important caveat)
One 4-vCPU / 15 GB container running **everything**: PostgreSQL 17 (Docker, default config), the producer and all worker processes. No network latency between app and DB. Numbers are a lower bound on what dedicated Fargate tasks + RDS would do for CPU, and an optimistic bound for DB round-trip latency (RDS adds ~0.5–1 ms per query). **Re-run against staging RDS before relying on these numbers for sizing.**

## Results

### Throughput (backlog drain: all runs enqueued, then workers started)
| Workers × concurrency | Runs | Steps | Wall (s) | Steps/s | Runs/s | Enqueue (runs/s, 1 producer) |
|---|---|---|---|---|---|---|
| 4 × 8 | 2,000 | 6,000 | 27.7 | **216** | 72 | 116 |
| 2 × 16 | 2,000 | 6,000 | 30.7 | 195 | 65 | 122 |
| 1 × 1 | 500 | 1,500 | 64.7 | 23 | 7.7 | 108 |

Single-slot cost is ~43 ms per step (20 ms synthetic work + ~23 ms engine/queue/DB overhead including 2 transactions, row locks, job bookkeeping). With 32 slots the bottleneck is the shared 4 vCPUs (Postgres + 4 Python processes), not the queue design.

### Latency (open loop: workers running, producer enqueues at a fixed rate)
| Arrival rate | Load vs measured capacity | Steps | Pickup p50 | p95 | p99 | max |
|---|---|---|---|---|---|---|
| 30 runs/s (90 steps/s) | ~41 % | 2,700 | **22 ms** | 138 ms | 277 ms | 840 ms |
| 60 runs/s (180 steps/s) | ~83 % | 5,400 | **76 ms** | 303 ms | 347 ms | 813 ms |

"Pickup" = step row created → step claimed by a worker (includes LISTEN/NOTIFY wake-up and queue fetch).

### Integrity (all six runs)
* **0 duplicate step executions**, **0 runs with missing steps**, every run `succeeded` (7,400 runs / 22,200 steps total, incl. the 200-run harness validation).
* Combined with `test_worker_crash_recovery.py` (real SIGKILL) and the duplicate-delivery test, this supports the engine's exactly-once *effect* claim for step transitions.

## Interpretation for ADPILOT
* MVP target load is far below this: even 500 orgs × hourly sync of 10 accounts + daily optimization is < 2 jobs/s on average, with bursts absorbed in seconds.
* Expected first bottleneck at scale: Postgres CPU from per-step transactions + audit inserts, not Procrastinate itself. Mitigations if ever needed: batch sync writes, larger RDS class, move high-volume non-workflow jobs (metric sync) off the workflow engine onto plain tasks.
* Pickup latency of tens of ms is irrelevant for AI steps (seconds) and acceptable for UI-triggered short steps.

## Follow-ups
* Re-run on staging-equivalent infrastructure (runbook below) once AWS access exists; record results here.
* ~~Add a periodic queue-depth / oldest-job-age metric and alarm~~ — done in M0 finalization:
  `platform.emit_queue_metrics` (EMF, namespace `ADPILOT/Queue`) + CloudWatch alarms in
  `infra/terraform/envs/staging/observability.tf`. Thresholds are to be tuned from the staging run.

## Staging load-test runbook (not executed — staging does not exist yet)

**Never run `scripts/loadtest_queue.py` against the staging RDS instance.** It drops/creates its own
database and runs `bootstrap.sql` with fixed passwords, which resets the cluster-wide role passwords
and would break the running staging services. The script (guard: `backend/scripts/loadtest_guard.py`,
unit-tested) refuses every non-local host unless `--i-understand-this-resets-role-passwords-on <exact host>`
is given, and always refuses hosts containing `stag`/`prod` and RDS endpoints not named `adpilot-loadtest-*`.

Goal: measure the same code path on Fargate + an RDS instance of the staging class, and validate the
queue alarms, without touching staging data.

1. **Throw-away database server** (human with AWS access): restore nothing — create a temporary RDS
   PostgreSQL 17 instance of the staging class (`db.t4g.small`, gp3, same parameter group, single-AZ)
   in the staging data subnets/security group, tagged `Project=adpilot, Environment=staging,
   Purpose=loadtest`. Record its identifier; it is deleted in step 6. (Not in Terraform on purpose:
   it must not share state with staging.)
2. **Runner**: the runtime backend image contains neither `scripts/` nor `uv`, so build a load-test
   image from the backend Dockerfile's `build` stage plus `COPY scripts ./scripts` (follow-up: add a
   `loadtest` target), push it as `adpilot/backend:loadtest-<sha>`, and register a temporary task
   definition (ECS cannot override the image at RunTask) using the worker's execution/task roles,
   network and log group. Run it once with
   `python scripts/loadtest_queue.py --i-understand-this-resets-role-passwords-on <endpoint> ...`
   (the throw-away instance's identifier MUST start with `adpilot-loadtest-`) and `ADP_TEST_ADMIN_URL` pointing at the
   throw-away instance's master user, injected as an ECS secret from its RDS-managed secret — never on
   the command line. Worker processes run inside the task, so size it like the worker service
   (0.5 vCPU / 1 GB) and once at 1 vCPU / 2 GB. Deregister the task definition afterwards.
3. **Runs** (same as the local baseline, for comparison):
   * backlog drain: `--runs 1000 --orgs 20 --workers 2 --concurrency 8` and `--workers 4`;
   * open loop: `--rate 20` and `--rate 50` for ≥ 5 minutes each.
4. **Record**: the JSON report (throughput, p50/p95/p99 pickup and end-to-end latency, lost/duplicate
   runs — must be 0), RDS CPU, connections, IOPS and `ReadLatency/WriteLatency` from CloudWatch, task
   CPU/memory.
5. **Alarm validation** (on staging itself, separately, with the real worker service): scale the
   worker service to 0 for 5 minutes → expect `queue-no-active-worker` to alarm and recover after
   scaling back; enqueue a burst via the demo workflow → observe `QueuedJobs` and
   `OldestQueuedJobAgeSeconds` in `ADPILOT/Queue`.
6. **Clean-up**: delete the throw-away instance without final snapshot; confirm in the console that
   no `Purpose=loadtest` resources remain; add results and the measured cost to this report.

Acceptance: 0 lost and 0 duplicate step executions; drain throughput ≥ 10× the MVP estimate
(≈ 2 jobs/s → ≥ 20 steps/s); p95 pickup latency < 1 s at `--rate 20`; alarms fire and clear as
expected. Until this has been executed, the numbers above are **local-only**.
