"""Procrastinate tasks of the workflow engine (imported by the worker)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import adpilot.workflows.definitions  # noqa: F401  (registers workflow definitions)
from adpilot.core.jobs import job_app, tenant_task


@tenant_task(name="workflows.run_step", queue="default")
async def run_step(step_id: str) -> None:
    from adpilot.workflows.engine.engine import execute_step

    await execute_step(uuid.UUID(step_id))


@job_app.periodic(cron="*/1 * * * *", periodic_id="retry_stalled_jobs")
@job_app.task(
    name="platform.retry_stalled_jobs", queue="default", queueing_lock="retry_stalled_jobs", pass_context=True
)
async def retry_stalled_jobs(context: object, timestamp: int) -> None:
    """Re-deliver jobs whose worker stopped heart-beating (crash recovery, Q-04)."""
    stalled = await job_app.job_manager.get_stalled_jobs(seconds_since_heartbeat=60)
    for job in stalled:
        await job_app.job_manager.retry_job(job)


@job_app.periodic(cron="*/1 * * * *", periodic_id="emit_queue_metrics")
@job_app.task(
    name="platform.emit_queue_metrics",
    queue="default",
    queueing_lock="emit_queue_metrics",  # at most one waiting run
    lock="emit_queue_metrics",  # at most one running run (no concurrent emission)
    retry=0,  # a failed minute is skipped, never re-emitted later
)
async def emit_queue_metrics(timestamp: int) -> None:
    """Queue depth/age, stalled/failed/retried jobs, worker heartbeat, start latency and
    workflow failures for the minute ending at `timestamp` (non-overlapping windows).

    Duplicates: every worker runs the periodic deferrer, but the database de-duplicates by
    (task, periodic id, timestamp); `queueing_lock` + `lock` serialise runs. The only remaining
    duplicate is a stalled run re-delivered by `retry_stalled_jobs` after it already wrote its
    lines — it re-emits the SAME window, so the alarms use `Maximum` (idempotent), not `Sum`.
    No `cloudwatch:PutMetricData` is needed: CloudWatch extracts EMF from the log stream
    (only `logs:PutLogEvents`, granted to the execution role by the awslogs driver)."""
    from adpilot.core import queue_metrics
    from adpilot.core.config import get_settings
    from adpilot.core.db import get_database
    from adpilot.core.jobs import QUEUES

    end = datetime.fromtimestamp(timestamp, tz=UTC)
    async with get_database().transaction() as session:
        snapshot = await queue_metrics.collect(
            session, queues=QUEUES, window_start=end - timedelta(minutes=1), window_end=end
        )
    queue_metrics.emit(snapshot, get_settings().env.value)
