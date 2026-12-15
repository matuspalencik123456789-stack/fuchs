"""Durable workflow engine v0 (WORKFLOW_ARCHITECTURE.md §2).

Guarantees:
* Run/step state lives in Postgres; the next step's job is enqueued in the SAME
  transaction that records the previous step's result (no lost or orphan steps).
* Step handlers run OUTSIDE a DB transaction (no long transactions during LLM calls).
* Duplicate job delivery is harmless: a step that is not `pending/running` with the
  expected attempt is skipped.
* A crash mid-step leaves the step `running`; Procrastinate's stalled-job recovery
  re-delivers it and the handler re-executes (handlers must be idempotent).
* Pause: no new step starts while a run is paused. A job delivered for a paused run
  parks its step (`pending`, no job). A step already in flight finishes and its
  output is recorded; its successor is created but parked. Resume enqueues exactly
  the parked steps. Signals are refused while paused; cancel is always allowed.
"""

from __future__ import annotations

import asyncio
import traceback
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from adpilot.core.db import get_database
from adpilot.core.errors import Conflict, NotFound
from adpilot.core.ids import new_id
from adpilot.core.jobs import defer_in_transaction, job_app
from adpilot.modules.audit import service as audit
from adpilot.workflows.engine.definition import StepContext, StepSpec, WorkflowDefinition, get_definition
from adpilot.workflows.engine.models import WorkflowRun, WorkflowStep

log = structlog.get_logger(__name__)

TERMINAL_RUN = {"succeeded", "failed", "cancelled"}


def _now() -> datetime:
    return datetime.now(UTC)


async def _enqueue(session: AsyncSession, spec: StepSpec, step: WorkflowStep, delay_s: int | None = None) -> None:
    from adpilot.workflows.engine.tasks import run_step

    step.job_id = await defer_in_transaction(
        session,
        run_step,
        queue=spec.queue,
        queueing_lock=f"wf-step:{step.id}",
        schedule_in_seconds=delay_s,
        step_id=str(step.id),
    )


async def _schedule(
    session: AsyncSession, run: WorkflowRun, spec: StepSpec, step: WorkflowStep, delay_s: int | None = None
) -> None:
    """Enqueue unless the run is paused; paused steps are parked (job_id NULL) for resume()."""
    if run.paused_at is not None:
        step.job_id = None
        return
    await _enqueue(session, spec, step, delay_s)


def _set_active_status(run: WorkflowRun, status: str) -> None:
    run.status = "paused" if run.paused_at is not None else status


async def start(
    session: AsyncSession,
    definition: WorkflowDefinition,
    payload: BaseModel,
    *,
    organization_id: uuid.UUID,
    client_id: uuid.UUID | None,
    idempotency_key: str,
    started_by: uuid.UUID | None,
    subject_id: uuid.UUID | None = None,
) -> tuple[WorkflowRun, bool]:
    """Returns (run, created). Re-using an idempotency key returns the original run."""
    existing = (
        await session.execute(select(WorkflowRun).where(WorkflowRun.idempotency_key == idempotency_key))
    ).scalar_one_or_none()
    if existing is not None:
        if existing.definition_key != definition.key or existing.client_id != client_id:
            raise Conflict("idempotency key reused for a different request", code="idempotency.key_reused")
        return existing, False
    run = WorkflowRun(
        id=new_id(),
        organization_id=organization_id,
        client_id=client_id,
        definition_key=definition.key,
        definition_version=definition.version,
        subject_type=definition.subject_type,
        subject_id=subject_id,
        status="running",
        input=payload.model_dump(mode="json"),
        idempotency_key=idempotency_key,
        started_by=started_by,
    )
    session.add(run)
    await session.flush()
    step = WorkflowStep(
        id=new_id(),
        organization_id=organization_id,
        run_id=run.id,
        step_key=definition.first.key,
        attempt=1,
        status="pending",
    )
    session.add(step)
    await session.flush()
    await _enqueue(session, definition.first, step)
    await audit.record(
        session,
        "workflow.started",
        "workflow_run",
        run.id,
        client_id=client_id,
        after={"definition": definition.key, "version": definition.version},
    )
    return run, True


async def _completed_outputs(session: AsyncSession, run_id: uuid.UUID) -> dict[str, dict[str, Any]]:
    rows = await session.execute(
        select(WorkflowStep.step_key, WorkflowStep.output).where(
            WorkflowStep.run_id == run_id, WorkflowStep.status == "succeeded"
        )
    )
    return {key: output or {} for key, output in rows}


async def _advance(
    session: AsyncSession, run: WorkflowRun, definition: WorkflowDefinition, spec: StepSpec, output: dict[str, Any]
) -> None:
    next_key = spec.resolve_next(output)
    if next_key is None:
        run.status, run.finished_at, run.paused_at = "succeeded", _now(), None
        await audit.record(session, "workflow.succeeded", "workflow_run", run.id, client_id=run.client_id)
        return
    next_spec = definition.step(next_key)
    step = WorkflowStep(
        id=new_id(), organization_id=run.organization_id, run_id=run.id, step_key=next_key, attempt=1, status="pending"
    )
    session.add(step)
    await session.flush()
    await _schedule(session, run, next_spec, step)


async def _lock(session: AsyncSession, step_id: uuid.UUID) -> tuple[WorkflowStep, WorkflowRun] | None:
    step = (
        await session.execute(select(WorkflowStep).where(WorkflowStep.id == step_id).with_for_update())
    ).scalar_one_or_none()
    if step is None:
        return None
    run = (
        await session.execute(select(WorkflowRun).where(WorkflowRun.id == step.run_id).with_for_update())
    ).scalar_one()
    return step, run


def _cancel_in_tx(run: WorkflowRun, step: WorkflowStep | None) -> None:
    run.status, run.finished_at, run.paused_at = "cancelled", _now(), None
    if step is not None and step.status not in ("succeeded", "failed"):
        step.status, step.finished_at = "cancelled", _now()


async def execute_step(step_id: uuid.UUID) -> None:
    db = get_database()
    # --- Tx A: claim the step -------------------------------------------------
    async with db.transaction() as session:
        locked = await _lock(session, step_id)
        if locked is None:
            # Not visible under this job's tenant context: wrong org or deleted. Fail closed.
            log.error("workflow.step_not_found_in_tenant", step_id=str(step_id))
            raise NotFound("workflow step not found in tenant context")
        step, run = locked
        if step.status not in ("pending", "running"):
            log.info("workflow.step_already_handled", step_id=str(step_id), status=step.status)
            return
        if run.cancel_requested_at is not None or run.status == "cancelled":
            _cancel_in_tx(run, step)
            return
        if run.paused_at is not None:
            # Park the step; resume() re-enqueues it. Covers re-delivery of a crashed step too.
            step.status, step.job_id = "pending", None
            log.info("workflow.step_parked_paused", step_id=str(step_id))
            return
        definition = get_definition(run.definition_key, run.definition_version)
        spec = definition.step(step.step_key)
        outputs = await _completed_outputs(session, run.id)
        attempt = step.attempt

        async def is_cancelled() -> bool:
            async with db.transaction() as s:
                value = (
                    await s.execute(select(WorkflowRun.cancel_requested_at).where(WorkflowRun.id == run.id))
                ).scalar_one()
                return value is not None

        sc = StepContext(
            run_id=run.id,
            step_id=step.id,
            step_key=step.step_key,
            attempt=attempt,
            organization_id=run.organization_id,
            client_id=run.client_id,
            input=dict(run.input),
            outputs=outputs,
            started_by=run.started_by,
            is_cancelled=is_cancelled,
        )
        if spec.kind == "wait":
            assert spec.wait_key is not None
            step.status, step.wait_key, step.started_at = "waiting", spec.wait_key(sc), _now()
            _set_active_status(run, "waiting")
            return
        step.status, step.started_at = "running", step.started_at or _now()
        _set_active_status(run, "running")

    # --- run handler outside any transaction ---------------------------------
    assert spec.handler is not None
    output: dict[str, Any] | None = None
    error: Exception | None = None
    try:
        async with asyncio.timeout(spec.timeout_s):
            output = await spec.handler(sc)
    except Exception as exc:  # noqa: BLE001 - recorded on the step, never swallowed silently
        error = exc
        log.warning("workflow.step_failed", step=spec.key, attempt=attempt, error=repr(exc))

    # --- Tx B: record result and enqueue the next step atomically -------------
    async with db.transaction() as session:
        locked = await _lock(session, step_id)
        assert locked is not None
        step, run = locked
        if step.status != "running" or step.attempt != attempt:
            return
        if run.cancel_requested_at is not None:
            _cancel_in_tx(run, step)
            await audit.record(session, "workflow.cancelled", "workflow_run", run.id, client_id=run.client_id)
            return
        step.finished_at = _now()
        if error is None:
            step.status, step.output = "succeeded", output or {}
            await _advance(session, run, definition, spec, step.output)
            return
        step.status = "failed"
        step.error = {
            "type": type(error).__name__,
            "message": str(error)[:2000],
            "trace": "".join(traceback.format_exception_only(error))[:2000],
        }
        if spec.retry.should_retry(error, attempt):
            retry = WorkflowStep(
                id=new_id(),
                organization_id=run.organization_id,
                run_id=run.id,
                step_key=spec.key,
                attempt=attempt + 1,
                status="pending",
            )
            session.add(retry)
            await session.flush()
            await _schedule(session, run, spec, retry, delay_s=spec.retry.delay_for(attempt))
            return
        run.status, run.finished_at, run.paused_at = "failed", _now(), None
        run.error = {"step": spec.key, **step.error}
        await audit.record(
            session,
            "workflow.failed",
            "workflow_run",
            run.id,
            client_id=run.client_id,
            after={"step": spec.key, "error": step.error["type"]},
        )


async def signal(session: AsyncSession, run: WorkflowRun, step_key: str, payload: dict[str, Any]) -> None:
    step = (
        await session.execute(
            select(WorkflowStep)
            .where(WorkflowStep.run_id == run.id, WorkflowStep.step_key == step_key, WorkflowStep.status == "waiting")
            .with_for_update()
        )
    ).scalar_one_or_none()
    if run.paused_at is not None:
        raise Conflict("run is paused; resume it first", code="workflow.paused")
    if step is None or run.status != "waiting":
        raise Conflict("run is not waiting on this step", code="workflow.not_waiting")
    definition = get_definition(run.definition_key, run.definition_version)
    step.status, step.output, step.finished_at = "succeeded", payload, _now()
    run.status = "running"
    await audit.record(
        session, "workflow.signalled", "workflow_run", run.id, client_id=run.client_id, after={"step": step_key}
    )
    await _advance(session, run, definition, definition.step(step_key), payload)


async def cancel(session: AsyncSession, run: WorkflowRun) -> list[int]:
    """Request cancellation. Returns queued job ids to cancel after commit."""
    if run.status in TERMINAL_RUN:
        raise Conflict(f"run is already {run.status}", code="workflow.terminal")
    run.cancel_requested_at = _now()
    steps = (
        (
            await session.execute(
                select(WorkflowStep).where(
                    WorkflowStep.run_id == run.id, WorkflowStep.status.in_(("pending", "waiting"))
                )
            )
        )
        .scalars()
        .all()
    )
    running = (
        await session.execute(
            select(WorkflowStep.id).where(WorkflowStep.run_id == run.id, WorkflowStep.status == "running")
        )
    ).first()
    if running is None:
        for s in steps:
            s.status, s.finished_at = "cancelled", _now()
        run.status, run.finished_at, run.paused_at = "cancelled", _now(), None
    await audit.record(session, "workflow.cancel_requested", "workflow_run", run.id, client_id=run.client_id)
    return [s.job_id for s in steps if s.job_id is not None]


async def pause(session: AsyncSession, run: WorkflowRun, user_id: uuid.UUID | None) -> None:
    if run.status in TERMINAL_RUN:
        raise Conflict(f"run is already {run.status}", code="workflow.terminal")
    if run.paused_at is not None:
        raise Conflict("run is already paused", code="workflow.already_paused")
    run.paused_at, run.paused_by, run.status = _now(), user_id, "paused"
    await audit.record(session, "workflow.paused", "workflow_run", run.id, client_id=run.client_id)


async def resume(session: AsyncSession, run: WorkflowRun) -> int:
    """Clear the pause and enqueue parked steps. Returns the number of steps enqueued."""
    if run.paused_at is None:
        raise Conflict("run is not paused", code="workflow.not_paused")
    if run.cancel_requested_at is not None:
        raise Conflict("run is being cancelled", code="workflow.cancelling")
    steps = (
        (
            await session.execute(
                select(WorkflowStep)
                .where(WorkflowStep.run_id == run.id, WorkflowStep.status.in_(("pending", "waiting", "running")))
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    # status and paused_at change together (ck_workflow_runs_paused_status)
    run.paused_at, run.paused_by = None, None
    run.status = "waiting" if any(s.status == "waiting" for s in steps) else "running"
    definition = get_definition(run.definition_key, run.definition_version)
    parked = [s for s in steps if s.status == "pending" and s.job_id is None]
    for step in parked:
        await _enqueue(session, definition.step(step.step_key), step)
    await audit.record(
        session, "workflow.resumed", "workflow_run", run.id, client_id=run.client_id, after={"enqueued": len(parked)}
    )
    return len(parked)


async def cancel_jobs(job_ids: list[int]) -> None:
    for job_id in job_ids:
        try:
            await job_app.job_manager.cancel_job_by_id_async(job_id, abort=True)
        except Exception as exc:  # noqa: BLE001 - best effort; the engine re-checks cancellation
            log.warning("workflow.job_cancel_failed", job_id=job_id, error=repr(exc))


async def retry_step(session: AsyncSession, run: WorkflowRun, step_key: str) -> WorkflowStep:
    if run.status != "failed":
        raise Conflict("only failed runs can be retried", code="workflow.not_failed")
    last = (
        await session.execute(
            select(WorkflowStep)
            .where(WorkflowStep.run_id == run.id, WorkflowStep.step_key == step_key)
            .order_by(WorkflowStep.attempt.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if last is None or last.status != "failed":
        raise Conflict("step has not failed", code="workflow.step_not_failed")
    definition = get_definition(run.definition_key, run.definition_version)
    step = WorkflowStep(
        id=new_id(),
        organization_id=run.organization_id,
        run_id=run.id,
        step_key=step_key,
        attempt=last.attempt + 1,
        status="pending",
    )
    session.add(step)
    run.status, run.error, run.finished_at = "running", None, None
    await session.flush()
    await _schedule(session, run, definition.step(step_key), step)
    await audit.record(
        session,
        "workflow.step_retried",
        "workflow_run",
        run.id,
        client_id=run.client_id,
        after={"step": step_key, "attempt": step.attempt},
    )
    return step


async def get_run(session: AsyncSession, run_id: uuid.UUID) -> WorkflowRun:
    run = (await session.execute(select(WorkflowRun).where(WorkflowRun.id == run_id))).scalar_one_or_none()
    if run is None:
        raise NotFound("workflow run not found")
    return run


async def list_steps(session: AsyncSession, run_id: uuid.UUID) -> list[WorkflowStep]:
    return list(
        (
            await session.execute(
                select(WorkflowStep)
                .where(WorkflowStep.run_id == run_id)
                .order_by(WorkflowStep.created_at, WorkflowStep.attempt)
            )
        ).scalars()
    )
