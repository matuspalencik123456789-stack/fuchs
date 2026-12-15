"""Workflow queue load test (WORKFLOW_ARCHITECTURE.md §10, spike Q-04 follow-up).

Measures the Postgres-backed path end to end — transactional enqueue, Procrastinate
delivery to several worker *processes*, tenant-context binding per job, step state
transitions and next-step enqueue — using a synthetic 3-step workflow whose steps
sleep to simulate I/O. No AI calls, no external services.

    uv run python scripts/loadtest_queue.py --runs 1000 --orgs 20 --workers 4 --concurrency 8

Needs a PostgreSQL superuser URL in ADP_TEST_ADMIN_URL; creates/drops database
`adpilot_load`. Prints a JSON report; exit code 1 if any run is lost or a step is
executed twice.

DESTRUCTIVE for the target server (see scripts/loadtest_guard.py): it resets the passwords of
the cluster-wide ADPILOT roles. Non-local servers need `--i-understand-this-resets-role-passwords-on
<exact host>`; staging/production-looking hosts and non-`adpilot-loadtest-*` RDS endpoints are always
refused. Never point it at the staging RDS instance (staging runbook in
docs/architecture/spikes/loadtest-queue-2026-11-30.md).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
DB = "adpilot_load"
ADMIN = os.environ.get("ADP_TEST_ADMIN_URL", "postgresql://postgres:postgres@localhost:5432/postgres")
HOSTPORT = ADMIN.split("@", 1)[1].rsplit("/", 1)[0]
os.environ["ADP_DB_URL"] = f"postgresql+psycopg://adpilot_app:app@{HOSTPORT}/{DB}"
os.environ["ADP_DB_MIGRATOR_URL"] = f"postgresql+psycopg://adpilot_migrator:migrator@{HOSTPORT}/{DB}"
os.environ.setdefault("ADP_LOG_LEVEL", "WARNING")
os.environ.setdefault("ADP_LOG_JSON", "false")

from pydantic import BaseModel  # noqa: E402

from adpilot.workflows.engine.definition import (  # noqa: E402
    RetryPolicy,
    StepContext,
    StepSpec,
    WorkflowDefinition,
    register,
)

STEP_SLEEP_S = float(os.environ.get("ADP_LOADTEST_STEP_SLEEP_MS", "20")) / 1000


class LoadInput(BaseModel):
    n: int = 0


async def _work(sc: StepContext) -> dict[str, Any]:
    await asyncio.sleep(STEP_SLEEP_S)
    return {"step": sc.step_key, "attempt": sc.attempt}


LOADTEST = register(
    WorkflowDefinition(
        key="loadtest_chain",
        version=1,
        input_model=LoadInput,
        start_permission="client.read",
        steps=(
            StepSpec(key="s1", handler=_work, next="s2", retry=RetryPolicy(max_attempts=1)),
            StepSpec(key="s2", handler=_work, next="s3", retry=RetryPolicy(max_attempts=1)),
            StepSpec(key="s3", handler=_work, next=None, retry=RetryPolicy(max_attempts=1)),
        ),
    )
)


def _prepare_database() -> None:
    import psycopg

    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{DB}'")
        conn.execute(f'DROP DATABASE IF EXISTS "{DB}"')
    subprocess.run(
        [
            "psql",
            ADMIN,
            "-q",
            "-v",
            "migrator_password=migrator",
            "-v",
            "app_password=app",
            "-v",
            "ops_password=ops",
            "-v",
            f"dbname={DB}",
            "-f",
            str(BACKEND.parent / "infra" / "db" / "bootstrap.sql"),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["uv", "run", "--no-sync", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        check=True,
        capture_output=True,
        env=dict(os.environ),
    )


def _seed_orgs(n: int) -> list[uuid.UUID]:
    import psycopg

    from adpilot.core.ids import new_id

    orgs = [new_id() for _ in range(n)]
    with psycopg.connect(ADMIN.rsplit("/", 1)[0] + f"/{DB}", autocommit=True) as conn:
        for i, org in enumerate(orgs):
            conn.execute(
                "INSERT INTO app.organizations (id, slug, name) VALUES (%s, %s, %s)",
                (org, f"load-{i}-{org.hex[:8]}", f"Load {i}"),
            )
    return orgs


async def _enqueue(orgs: list[uuid.UUID], runs: int, rate: float | None = None) -> float:
    from adpilot.core.db import get_database
    from adpilot.core.jobs import job_app
    from adpilot.core.tenancy import Actor, TenantContext, bind_context
    from adpilot.workflows.engine import engine

    started = time.monotonic()
    async with job_app.open_async():
        for i in range(runs):
            if rate:  # open-loop arrivals at a fixed rate (latency measurement mode)
                delay = started + i / rate - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
            org = orgs[i % len(orgs)]
            with bind_context(TenantContext(org, Actor.system())):
                async with get_database().transaction() as session:
                    await engine.start(
                        session,
                        LOADTEST,
                        LoadInput(n=i),
                        organization_id=org,
                        client_id=None,
                        idempotency_key=f"load-{i}",
                        started_by=None,
                    )
    await get_database().dispose()
    return time.monotonic() - started


def _status(conn: Any) -> tuple[int, int]:
    done, total = conn.execute(
        "SELECT count(*) FILTER (WHERE status IN ('succeeded','failed','cancelled')), count(*) FROM app.workflow_runs"
    ).fetchone()
    return int(done), int(total)


def _report(conn: Any, runs: int, wall: float, enqueue_s: float, args: argparse.Namespace) -> dict[str, Any]:
    statuses = dict(conn.execute("SELECT status, count(*) FROM app.workflow_runs GROUP BY status").fetchall())
    steps = conn.execute(
        "SELECT step_key, extract(epoch FROM started_at - created_at) "
        "FROM app.workflow_steps WHERE status = 'succeeded'"
    ).fetchall()
    # s1 rows were enqueued before workers started (backlog drain); s2/s3 are enqueued by
    # workers in the same transaction that finished the previous step (steady state).
    if args.rate:  # open loop: every step is a fresh arrival, no backlog
        pickup = sorted(float(r[1]) * 1000 for r in steps)
        backlog: list[float] = []
    else:
        pickup = sorted(float(r[1]) * 1000 for r in steps if r[0] != "s1")
        backlog = sorted(float(r[1]) * 1000 for r in steps if r[0] == "s1")
    duplicates = conn.execute(
        "SELECT count(*) FROM (SELECT run_id, step_key FROM app.workflow_steps WHERE status = 'succeeded' "
        "GROUP BY run_id, step_key HAVING count(*) > 1) d"
    ).fetchone()[0]
    incomplete = conn.execute(
        "SELECT count(*) FROM app.workflow_runs r WHERE (SELECT count(*) FROM app.workflow_steps s "
        "WHERE s.run_id = r.id AND s.status = 'succeeded') <> 3"
    ).fetchone()[0]

    def pct(values: list[float], p: float) -> float:
        return round(values[min(len(values) - 1, int(p * len(values)))], 1) if values else 0.0

    return {
        "params": {
            "mode": f"open-loop {args.rate} runs/s" if args.rate else "backlog drain",
            "runs": runs,
            "orgs": args.orgs,
            "workers": args.workers,
            "concurrency": args.concurrency,
            "step_sleep_ms": STEP_SLEEP_S * 1000,
            "steps_per_run": 3,
        },
        "enqueue": {"seconds": round(enqueue_s, 2), "runs_per_s": round(runs / enqueue_s, 1)},
        "execution": {
            "wall_seconds": round(wall, 2),
            "steps": len(steps),
            "steps_per_s": round(len(steps) / wall, 1),
            "runs_per_s": round(runs / wall, 1),
        },
        "backlog_first_step_wait_ms": {"p50": pct(backlog, 0.5), "p95": pct(backlog, 0.95)},
        "steady_state_pickup_latency_ms": {
            "p50": pct(pickup, 0.5),
            "p95": pct(pickup, 0.95),
            "p99": pct(pickup, 0.99),
            "max": round(pickup[-1], 1) if pickup else 0.0,
            "mean": round(statistics.fmean(pickup), 1) if pickup else 0.0,
        },
        "integrity": {
            "run_statuses": statuses,
            "duplicate_step_executions": int(duplicates),
            "runs_missing_steps": int(incomplete),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=1000)
    parser.add_argument("--orgs", type=int, default=20)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument(
        "--rate", type=float, default=None, help="open-loop mode: start workers first, then enqueue at RATE runs/s"
    )
    parser.add_argument(
        "--i-understand-this-resets-role-passwords-on",
        dest="confirmed_host",
        metavar="HOST",
        help="required for any non-local server: the exact host name; the server MUST be disposable",
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if not args.worker:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from loadtest_guard import UnsafeTarget, check_target

        try:
            host = check_target(ADMIN, args.confirmed_host)
        except UnsafeTarget as exc:
            parser.error(str(exc))
        if host not in {"localhost", "127.0.0.1", "::1"}:
            print(f"WARNING: resetting ADPILOT role passwords and dropping adpilot_load on {host}", file=sys.stderr)

    if args.worker:  # child process: run a worker with the load-test definition registered
        from adpilot.core.jobs import job_app

        async def _run() -> None:
            async with job_app.open_async():
                await job_app.run_worker_async(
                    queues=["default"], concurrency=args.concurrency, wait=True, install_signal_handlers=True
                )

        asyncio.run(_run())
        return 0

    import psycopg

    _prepare_database()
    orgs = _seed_orgs(args.orgs)

    def spawn() -> list[subprocess.Popen[bytes]]:
        return [
            subprocess.Popen(
                [sys.executable, __file__, "--worker", "--concurrency", str(args.concurrency)],
                cwd=BACKEND,
                env=dict(os.environ),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(args.workers)
        ]

    if args.rate:
        workers = spawn()
        time.sleep(3)  # let workers connect and LISTEN
        started = time.monotonic()
        enqueue_s = asyncio.run(_enqueue(orgs, args.runs, args.rate))
    else:
        enqueue_s = asyncio.run(_enqueue(orgs, args.runs))
        workers = spawn()
        started = time.monotonic()
    try:
        with psycopg.connect(ADMIN.rsplit("/", 1)[0] + f"/{DB}", autocommit=True) as conn:
            while time.monotonic() - started < args.timeout:
                done, total = _status(conn)
                if done == total:
                    break
                time.sleep(0.25)
            wall = time.monotonic() - started
            report = _report(conn, args.runs, wall, enqueue_s, args)
    finally:
        for w in workers:
            w.send_signal(signal.SIGTERM)
        for w in workers:
            try:
                w.wait(timeout=20)
            except subprocess.TimeoutExpired:
                w.kill()
    print(json.dumps(report, indent=2))
    ok = (
        report["integrity"]["duplicate_step_executions"] == 0
        and report["integrity"]["runs_missing_steps"] == 0
        and report["integrity"]["run_statuses"].get("succeeded") == args.runs
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
