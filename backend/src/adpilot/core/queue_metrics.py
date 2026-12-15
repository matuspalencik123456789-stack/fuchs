"""Queue and workflow health metrics (M0 observability baseline).

Collected once a minute by the `platform.emit_queue_metrics` periodic task and written to
stdout as CloudWatch Embedded Metric Format (EMF) lines; CloudWatch Logs extracts them into
metrics in the namespace `ADPILOT/Queue` (alarms: infra/terraform/envs/staging/observability.tf).
Locally the same lines are plain JSON logs. Only aggregate counts are emitted — never job
arguments, tenant ids or workflow ids.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TextIO

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

NAMESPACE = "ADPILOT/Queue"
STALLED_AFTER_SECONDS = 60  # same threshold as platform.retry_stalled_jobs

_QUEUE_SQL = text(
    """
    WITH runnable AS (
        SELECT j.queue_name,
               greatest(coalesce(j.scheduled_at, '-infinity'::timestamptz), e.enqueued_at) AS ready_since
          FROM procrastinate_jobs j
          LEFT JOIN LATERAL (
                SELECT max(ev.at) AS enqueued_at FROM procrastinate_events ev
                 WHERE ev.job_id = j.id AND ev.type IN ('deferred', 'deferred_for_retry', 'retried')
          ) e ON true
         WHERE j.status = 'todo' AND (j.scheduled_at IS NULL OR j.scheduled_at <= now())
    )
    SELECT q.queue_name,
           (SELECT count(*) FROM runnable r WHERE r.queue_name = q.queue_name) AS queued,
           coalesce((SELECT extract(epoch FROM now() - min(r.ready_since)) FROM runnable r
                      WHERE r.queue_name = q.queue_name), 0)::float8 AS oldest_age,
           (SELECT count(*) FROM procrastinate_jobs d
             WHERE d.queue_name = q.queue_name AND d.status = 'doing') AS running
      FROM unnest(CAST(:queues AS text[])) AS q(queue_name)
    """
)

_TOTALS_SQL = text(
    """
    SELECT
      (SELECT count(*) FROM procrastinate_jobs j
         LEFT JOIN procrastinate_workers w ON w.id = j.worker_id
        WHERE j.status = 'doing'
          AND (w.id IS NULL OR w.last_heartbeat < now() - make_interval(secs => :stalled))) AS stalled,
      (SELECT count(*) FROM procrastinate_events
        WHERE type = 'failed' AND at >= :start AND at < :end) AS failed,
      (SELECT count(*) FROM procrastinate_events
        WHERE type = 'deferred_for_retry' AND at >= :start AND at < :end) AS retried,
      (SELECT count(*) FROM procrastinate_workers
        WHERE last_heartbeat >= now() - make_interval(secs => :stalled)) AS active_workers,
      coalesce((SELECT extract(epoch FROM now() - max(last_heartbeat)) FROM procrastinate_workers), -1)::float8
        AS heartbeat_age,
      (SELECT coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM s.at - d.at)), 0)
         FROM procrastinate_events s
         JOIN LATERAL (SELECT max(e.at) AS at FROM procrastinate_events e
                        WHERE e.job_id = s.job_id AND e.at <= s.at
                          AND e.type IN ('deferred', 'deferred_for_retry', 'retried')) d ON true
        WHERE s.type = 'started' AND s.at >= :start AND s.at < :end AND d.at IS NOT NULL)::float8
        AS start_latency_p95
    """
)


@dataclass(frozen=True, slots=True)
class QueueStats:
    queue: str
    queued: int
    oldest_queued_age_seconds: float
    running: int


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    window_start: datetime
    window_end: datetime
    queues: list[QueueStats]
    stalled_jobs: int
    failed_jobs: int
    retried_jobs: int
    active_workers: int
    worker_heartbeat_age_seconds: float  # -1 when no worker has ever registered
    job_start_latency_p95_seconds: float
    workflow_runs_failed: int
    workflow_runs_running: int
    workflow_runs_waiting: int
    workflow_runs_paused: int
    oldest_running_workflow_age_seconds: float

    @property
    def queued_jobs(self) -> int:
        return sum(q.queued for q in self.queues)

    @property
    def oldest_queued_job_age_seconds(self) -> float:
        return max((q.oldest_queued_age_seconds for q in self.queues), default=0.0)

    @property
    def running_jobs(self) -> int:
        return sum(q.running for q in self.queues)


async def collect(
    session: AsyncSession, *, queues: tuple[str, ...], window_start: datetime, window_end: datetime
) -> QueueSnapshot:
    rows = (await session.execute(_QUEUE_SQL, {"queues": list(queues)})).all()
    totals = (
        await session.execute(_TOTALS_SQL, {"stalled": STALLED_AFTER_SECONDS, "start": window_start, "end": window_end})
    ).one()
    wf = (
        await session.execute(
            text("SELECT * FROM app.workflow_health_stats(:start, :end)"), {"start": window_start, "end": window_end}
        )
    ).one()
    return QueueSnapshot(
        window_start=window_start,
        window_end=window_end,
        queues=[QueueStats(r.queue_name, int(r.queued), float(r.oldest_age), int(r.running)) for r in rows],
        stalled_jobs=int(totals.stalled),
        failed_jobs=int(totals.failed),
        retried_jobs=int(totals.retried),
        active_workers=int(totals.active_workers),
        worker_heartbeat_age_seconds=float(totals.heartbeat_age),
        job_start_latency_p95_seconds=float(totals.start_latency_p95),
        workflow_runs_failed=int(wf.failed_runs),
        workflow_runs_running=int(wf.running_runs),
        workflow_runs_waiting=int(wf.waiting_runs),
        workflow_runs_paused=int(wf.paused_runs),
        oldest_running_workflow_age_seconds=float(wf.oldest_running_age_seconds),
    )


def _emf(environment: str, timestamp_ms: int, dimensions: dict[str, str], metrics: dict[str, tuple[float, str]]) -> str:
    doc: dict[str, Any] = {
        "_aws": {
            "Timestamp": timestamp_ms,
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [["Environment", *dimensions]],
                    "Metrics": [{"Name": name, "Unit": unit} for name, (_, unit) in metrics.items()],
                }
            ],
        },
        "event": "queue.metrics",
        "Environment": environment,
        **dimensions,
    }
    doc.update({name: value for name, (value, _) in metrics.items()})
    return json.dumps(doc, separators=(",", ":"))


def render_emf(snapshot: QueueSnapshot, environment: str) -> list[str]:
    ts = int(snapshot.window_end.timestamp() * 1000)
    lines = [
        _emf(
            environment,
            ts,
            {},
            {
                "QueuedJobs": (snapshot.queued_jobs, "Count"),
                "OldestQueuedJobAgeSeconds": (snapshot.oldest_queued_job_age_seconds, "Seconds"),
                "RunningJobs": (snapshot.running_jobs, "Count"),
                "StalledJobs": (snapshot.stalled_jobs, "Count"),
                "FailedJobs": (snapshot.failed_jobs, "Count"),
                "RetriedJobs": (snapshot.retried_jobs, "Count"),
                "ActiveWorkers": (snapshot.active_workers, "Count"),
                "WorkerHeartbeatAgeSeconds": (snapshot.worker_heartbeat_age_seconds, "Seconds"),
                "JobStartLatencyP95Seconds": (snapshot.job_start_latency_p95_seconds, "Seconds"),
                "WorkflowRunsFailed": (snapshot.workflow_runs_failed, "Count"),
                "WorkflowRunsRunning": (snapshot.workflow_runs_running, "Count"),
                "WorkflowRunsWaiting": (snapshot.workflow_runs_waiting, "Count"),
                "WorkflowRunsPaused": (snapshot.workflow_runs_paused, "Count"),
                "OldestRunningWorkflowAgeSeconds": (snapshot.oldest_running_workflow_age_seconds, "Seconds"),
            },
        )
    ]
    for q in snapshot.queues:
        lines.append(
            _emf(
                environment,
                ts,
                {"Queue": q.queue},
                {
                    "QueuedJobs": (q.queued, "Count"),
                    "OldestQueuedJobAgeSeconds": (q.oldest_queued_age_seconds, "Seconds"),
                    "RunningJobs": (q.running, "Count"),
                },
            )
        )
    return lines


def emit(snapshot: QueueSnapshot, environment: str, out: TextIO | None = None) -> None:
    stream = out or sys.stdout
    for line in render_emf(snapshot, environment):
        stream.write(line + "\n")
    stream.flush()
