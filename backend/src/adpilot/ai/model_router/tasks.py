"""Procrastinate tasks of the model router (imported by the worker via core.jobs import_paths)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text

from adpilot.ai.model_router.budget import month_key
from adpilot.ai.model_router.config import get_spend_guard, month_bounds
from adpilot.core.db import get_database
from adpilot.core.jobs import job_app


async def reconcile_spend(now: datetime) -> int:
    """Rewrite every org's cached monthly spend from the `llm_calls` ledger (source of truth) and
    drop reservations left behind by crashed workers. Returns the number of orgs reconciled."""
    month = month_key(now)
    start, end = month_bounds(month)
    async with get_database().transaction() as session:
        # Cross-tenant aggregate through a SECURITY DEFINER function (org id + sum only).
        rows = (
            await session.execute(
                text("SELECT organization_id, spent_micros_usd FROM app.ai_spend_by_org(:start, :end)"),
                {"start": start, "end": end},
            )
        ).all()
    guard = get_spend_guard()
    for org_id, spent in rows:
        await guard.reconcile(org_id, month, int(spent))
    return len(rows)


@job_app.periodic(cron="17 3 * * *", periodic_id="reconcile_ai_spend")
@job_app.task(
    name="platform.reconcile_ai_spend",
    queue="default",
    queueing_lock="reconcile_ai_spend",
    lock="reconcile_ai_spend",
    retry=2,
)
async def reconcile_ai_spend(timestamp: int) -> None:
    await reconcile_spend(datetime.fromtimestamp(timestamp, tz=UTC))
