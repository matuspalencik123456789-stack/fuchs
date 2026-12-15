"""Procrastinate job queue integration (ADR-0005, WORKFLOW_ARCHITECTURE.md §7).

* Jobs are enqueued *inside* the caller's DB transaction (`defer_in_transaction`),
  so a job exists if and only if the domain change that caused it committed.
* Every tenant job carries `organization_id` + actor in its args; the wrapper binds
  the TenantContext before the handler runs (fail closed if the org is not active).
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, ParamSpec, TypeVar

import procrastinate
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from adpilot.core.config import get_settings
from adpilot.core.db import get_database, raw_psycopg_connection
from adpilot.core.tenancy import Actor, ActorType, TenantContext, bind_context, require_context

log = structlog.get_logger(__name__)

P = ParamSpec("P")
R = TypeVar("R")

QUEUES = ("interactive", "ai", "ad_ops", "sync", "default")


def _conninfo() -> str:
    url = get_settings().db_url.get_secret_value()
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


job_app = procrastinate.App(
    connector=procrastinate.PsycopgConnector(conninfo=_conninfo()),
    import_paths=["adpilot.workflows.engine.tasks", "adpilot.ai.model_router.tasks"],
)


class OrganizationNotActive(Exception):
    pass


async def _assert_org_active() -> None:
    async with get_database().transaction() as session:
        status = (await session.execute(text("SELECT status FROM app.organizations"))).scalar_one_or_none()
    if status not in ("active", "trialing"):
        # Not found under RLS (wrong org) or suspended → fail closed.
        raise OrganizationNotActive(f"organization not active: {status!r}")


def tenant_task(
    *, name: str, queue: str = "default", retry: int | procrastinate.RetryStrategy = 0
) -> Callable[[Callable[..., Awaitable[Any]]], Any]:
    """Declare a tenant-scoped job. The handler is called with its own kwargs only;
    the tenant context is available via `require_context()`."""

    if queue not in QUEUES:
        raise ValueError(f"unknown queue {queue}")

    def decorator(fn: Callable[..., Awaitable[Any]]) -> Any:
        @job_app.task(name=name, queue=queue, retry=retry)
        @functools.wraps(fn)
        async def wrapper(
            *,
            organization_id: str,
            actor_type: str,
            actor_id: str | None,
            on_behalf_of: str | None = None,
            **kwargs: Any,
        ) -> Any:
            ctx = TenantContext(
                organization_id=uuid.UUID(organization_id),
                actor=Actor(
                    ActorType(actor_type),
                    uuid.UUID(actor_id) if actor_id else None,
                    uuid.UUID(on_behalf_of) if on_behalf_of else None,
                ),
                request_id=f"job:{name}",
            )
            with bind_context(ctx), structlog.contextvars.bound_contextvars(job=name):
                await _assert_org_active()
                return await fn(**kwargs)

        return wrapper

    return decorator


def _context_args() -> dict[str, Any]:
    ctx = require_context()
    if ctx.organization_id is None:
        raise RuntimeError("tenant jobs require an organization in context")
    return {
        "organization_id": str(ctx.organization_id),
        "actor_type": ctx.actor.type.value,
        "actor_id": str(ctx.actor.id) if ctx.actor.id else None,
        "on_behalf_of": str(ctx.actor.on_behalf_of) if ctx.actor.on_behalf_of else None,
    }


async def defer_in_transaction(
    session: AsyncSession,
    task: Any,
    *,
    lock: str | None = None,
    queueing_lock: str | None = None,
    priority: int = 0,
    queue: str | None = None,
    schedule_in_seconds: int | None = None,
    **kwargs: Any,
) -> int:
    """Enqueue `task` in the same transaction as `session` (transactional outbox
    semantics without an outbox relay)."""
    connection = await raw_psycopg_connection(session)
    options: dict[str, Any] = {
        "connection": connection,
        "lock": lock,
        "queueing_lock": queueing_lock,
        "priority": priority,
    }
    if queue is not None:
        if queue not in QUEUES:
            raise ValueError(f"unknown queue {queue}")
        options["queue"] = queue
    if schedule_in_seconds:
        options["schedule_in"] = {"seconds": schedule_in_seconds}
    deferrer = task.configure(**options)
    job_id: int = await deferrer.defer_async(**_context_args(), **kwargs)
    return job_id
