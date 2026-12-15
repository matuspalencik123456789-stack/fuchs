"""Agent runtime: aborting a run stops the in-flight model call quickly and records the run as
cancelled. ADK and the router both react to the abort signal; the router path alone is covered by
tests/unit/test_model_router.py::test_abort_cancels_in_flight_call."""

from __future__ import annotations

import asyncio
import dataclasses
import uuid

import pytest

from adpilot.ai.agents.demo_brief import DEMO_BRIEF_AGENT, BriefRequest
from adpilot.ai.model_router.config import get_fake_provider, get_router
from adpilot.ai.runtime_adk.runtime import run_agent
from adpilot.core.tenancy import Actor, TenantContext, bind_context


async def test_abort_cancels_in_flight_model_call(new_org, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    provider = get_fake_provider()
    router = dataclasses.replace(get_router())  # registry routes, fake provider
    abort = asyncio.Event()
    provider.delays["demo-brief"] = 5.0
    try:
        with bind_context(TenantContext(organization_id=uuid.UUID(org.id), actor=Actor.system())):
            task = asyncio.create_task(
                run_agent(DEMO_BRIEF_AGENT, BriefRequest(client_name="Acme"), router=router, abort_signal=abort)
            )
            await asyncio.sleep(0.2)
            abort.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2.0)
    finally:
        provider.delays.pop("demo-brief", None)
    row = superuser_conn.execute(
        "SELECT status, finished_at IS NOT NULL FROM app.agent_runs WHERE organization_id = %s", (org.id,)
    ).fetchone()
    assert row == ("cancelled", True)
