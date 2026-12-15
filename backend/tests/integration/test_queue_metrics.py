"""Queue metrics against the real schema: backlog, age, stalled jobs, worker heartbeat and the
cross-tenant workflow aggregate (SECURITY DEFINER function, no tenant context)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg

from adpilot.core import queue_metrics
from adpilot.core.db import get_database
from adpilot.core.jobs import QUEUES, job_app


async def _collect() -> queue_metrics.QueueSnapshot:
    end = datetime.now(UTC) + timedelta(seconds=1)
    async with get_database().transaction() as session:
        return await queue_metrics.collect(
            session, queues=QUEUES, window_start=end - timedelta(minutes=1), window_end=end
        )


async def test_backlog_age_stalled_and_failed_jobs(
    client: httpx.AsyncClient, superuser_conn: psycopg.Connection[Any]
) -> None:
    before = await _collect()
    # The `client` fixture's lifespan holds the shared job_app connector open; do not close it here.
    queued_id = await job_app.configure_task("platform.emit_queue_metrics", queue="sync").defer_async(
        timestamp=int(time.time())
    )
    stalled_worker = superuser_conn.execute(
        "INSERT INTO procrastinate_workers (last_heartbeat) VALUES (now() - interval '10 minutes') RETURNING id"
    ).fetchone()[0]
    stalled_job = superuser_conn.execute(
        "INSERT INTO procrastinate_jobs (queue_name, task_name, status, worker_id)"
        " VALUES ('ai', 'test.stalled', 'doing', %s) RETURNING id",
        (stalled_worker,),
    ).fetchone()[0]
    failed_job = superuser_conn.execute(
        "INSERT INTO procrastinate_jobs (queue_name, task_name, status) VALUES ('ai', 'test.failed', 'failed') RETURNING id"
    ).fetchone()[0]
    superuser_conn.execute("INSERT INTO procrastinate_events (job_id, type) VALUES (%s, 'failed')", (failed_job,))
    superuser_conn.execute(
        "UPDATE procrastinate_events SET at = now() - interval '30 seconds' WHERE job_id = %s", (queued_id,)
    )
    try:
        after = await _collect()
    finally:
        superuser_conn.execute(
            "DELETE FROM procrastinate_jobs WHERE id = ANY(%s)", ([queued_id, stalled_job, failed_job],)
        )
        superuser_conn.execute("DELETE FROM procrastinate_workers WHERE id = %s", (stalled_worker,))

    sync = next(q for q in after.queues if q.queue == "sync")
    assert sync.queued >= 1
    assert sync.oldest_queued_age_seconds >= 29
    assert after.stalled_jobs == before.stalled_jobs + 1
    assert after.failed_jobs == before.failed_jobs + 1
    assert {q.queue for q in after.queues} == set(QUEUES)


async def test_workflow_aggregate_sees_all_tenants_without_context(
    client: httpx.AsyncClient, superuser_conn: psycopg.Connection[Any]
) -> None:
    snapshot = await _collect()  # runs as adpilot_app with NO tenant context bound
    running, waiting = superuser_conn.execute(
        "SELECT count(*) FILTER (WHERE status = 'running'), count(*) FILTER (WHERE status = 'waiting')"
        " FROM app.workflow_runs"
    ).fetchone()
    assert snapshot.workflow_runs_running == running
    assert snapshot.workflow_runs_waiting == waiting


async def test_runtime_role_cannot_modify_alembic_version(superuser_conn: psycopg.Connection[Any]) -> None:
    privileges = {
        row[0]
        for row in superuser_conn.execute(
            "SELECT privilege_type FROM information_schema.role_table_grants"
            " WHERE table_name = 'alembic_version' AND grantee = 'adpilot_app'"
        )
    }
    assert privileges == {"SELECT"}
