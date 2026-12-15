"""EMF rendering: valid CloudWatch Embedded Metric Format, aggregates only."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta

from adpilot.core.queue_metrics import NAMESPACE, QueueSnapshot, QueueStats, emit, render_emf


def _snapshot() -> QueueSnapshot:
    end = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    return QueueSnapshot(
        window_start=end - timedelta(minutes=1),
        window_end=end,
        queues=[QueueStats("default", 3, 42.5, 1), QueueStats("ai", 0, 0.0, 0)],
        stalled_jobs=1,
        failed_jobs=2,
        retried_jobs=4,
        active_workers=2,
        worker_heartbeat_age_seconds=3.0,
        job_start_latency_p95_seconds=0.8,
        workflow_runs_failed=1,
        workflow_runs_running=5,
        workflow_runs_waiting=2,
        workflow_runs_paused=0,
        oldest_running_workflow_age_seconds=12.0,
    )


def test_emf_documents_are_valid_and_complete() -> None:
    lines = render_emf(_snapshot(), "staging")
    assert len(lines) == 3  # aggregate + one per queue
    docs = [json.loads(line) for line in lines]
    for doc in docs:
        directive = doc["_aws"]["CloudWatchMetrics"][0]
        assert doc["_aws"]["Timestamp"] == int(datetime(2026, 11, 30, 12, 0, tzinfo=UTC).timestamp() * 1000)
        assert directive["Namespace"] == NAMESPACE
        for dims in directive["Dimensions"]:
            assert all(isinstance(doc[d], str) for d in dims)
        for metric in directive["Metrics"]:
            assert isinstance(doc[metric["Name"]], int | float)
            assert metric["Unit"] in {"Count", "Seconds"}
    aggregate = docs[0]
    assert aggregate["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Environment"]]
    assert aggregate["QueuedJobs"] == 3
    assert aggregate["OldestQueuedJobAgeSeconds"] == 42.5
    assert aggregate["StalledJobs"] == 1
    assert aggregate["FailedJobs"] == 2
    assert aggregate["RetriedJobs"] == 4
    assert aggregate["ActiveWorkers"] == 2
    assert aggregate["WorkflowRunsFailed"] == 1
    per_queue = {d["Queue"]: d for d in docs[1:]}
    assert per_queue["default"]["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Environment", "Queue"]]
    assert per_queue["default"]["QueuedJobs"] == 3


def test_emit_writes_one_json_line_per_document() -> None:
    out = io.StringIO()
    emit(_snapshot(), "ci", out)
    lines = out.getvalue().splitlines()
    assert len(lines) == 3
    assert all(json.loads(line)["event"] == "queue.metrics" for line in lines)


def test_metrics_task_cannot_run_concurrently_or_retry() -> None:
    from adpilot.core.jobs import job_app
    from adpilot.workflows.engine import tasks

    task = tasks.emit_queue_metrics
    assert task.queueing_lock == "emit_queue_metrics"
    assert task.lock == "emit_queue_metrics"
    assert not task.retry_strategy  # no delayed re-emission of an old window
    periodic = [p for p in job_app.periodic_registry.periodic_tasks.values() if p.task.name == task.name]
    assert len(periodic) == 1 and periodic[0].cron == "*/1 * * * *"


def test_duplicate_emission_of_a_window_is_identical() -> None:
    # A re-delivered run re-emits the same window with the same timestamp and values, which
    # the `Maximum`-based alarms treat as one data point.
    snap = _snapshot()
    assert render_emf(snap, "staging") == render_emf(snap, "staging")
