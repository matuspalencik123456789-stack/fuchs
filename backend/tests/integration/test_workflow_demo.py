"""Walking-skeleton workflow: gather → ADK agent (fake model) → human wait → finalize."""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from tests.integration.conftest import add_member, create_client


async def _start(
    client: httpx.AsyncClient, org: Any, client_id: str, user: Any, key: str | None = None
) -> httpx.Response:
    return await client.post(
        f"/v1/organizations/{org.id}/clients/{client_id}/workflow-runs",
        json={"definition_key": "demo_client_brief", "input": {"focus": "spring sale"}},
        headers={**user.headers, "Idempotency-Key": key or uuid.uuid4().hex},
    )


async def _run(client: httpx.AsyncClient, org: Any, run_id: str, user: Any) -> dict[str, Any]:
    r = await client.get(f"/v1/organizations/{org.id}/workflow-runs/{run_id}", headers=user.headers)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def test_demo_workflow_end_to_end(client, new_org, run_worker, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    c = await create_client(client, org, industry="Outdoor gear")
    r = await _start(client, org, c["id"], org.owner)
    assert r.status_code == 202, r.text
    run_id = r.json()["workflow_run_id"]

    await run_worker()
    run = await _run(client, org, run_id, org.owner)
    assert run["status"] == "waiting", run
    steps = {s["step_key"]: s for s in run["steps"]}
    assert steps["gather"]["status"] == "succeeded"
    brief = steps["summarize"]["output"]["brief"]
    assert brief["focus_markets"] == ["DE", "AT"]  # came from the tenant-bound tool
    assert "spring sale" in brief["summary"]
    assert steps["await_ack"]["status"] == "waiting"

    # agent run persisted with model + tokens
    row = superuser_conn.execute(
        "SELECT status, model_ids, tokens_in, tokens_out FROM app.agent_runs WHERE workflow_run_id = %s", (run_id,)
    ).fetchone()
    assert row == ("succeeded", ["fake/demo-brief"], 125, 65)

    r = await client.post(
        f"/v1/organizations/{org.id}/workflow-runs/{run_id}/signal",
        json={"step_key": "await_ack", "payload": {"note": "looks good"}},
        headers=org.owner.headers,
    )
    assert r.status_code == 204, r.text
    await run_worker()
    run = await _run(client, org, run_id, org.owner)
    assert run["status"] == "succeeded"

    r = await client.get(
        f"/v1/organizations/{org.id}/audit-logs", params={"resource_id": run_id}, headers=org.owner.headers
    )
    actions = {e["action"] for e in r.json()}
    assert {"workflow.started", "workflow.signalled", "demo.brief_acknowledged", "workflow.succeeded"} <= actions
    assert (await client.get(f"/v1/organizations/{org.id}/audit-logs/verify", headers=org.owner.headers)).json() == {
        "valid": True
    }


async def test_idempotent_start(client, new_org) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    c = await create_client(client, org)
    key = uuid.uuid4().hex
    first = await _start(client, org, c["id"], org.owner, key)
    second = await _start(client, org, c["id"], org.owner, key)
    assert first.json()["workflow_run_id"] == second.json()["workflow_run_id"]
    assert first.json()["created"] is True and second.json()["created"] is False


async def test_transient_model_failure_is_retried(client, new_org, run_worker, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    from adpilot.ai.model_router.config import get_fake_provider

    org = await new_org()
    c = await create_client(client, org)
    await run_worker()  # drain jobs left by other tests
    # The router retries a transient error twice on the same model (max_retries=2) and the demo
    # route has no fallback, so three failures exhaust it → ModelUnavailable → workflow-level retry.
    get_fake_provider().failures["demo-brief"] = 3
    run_id = (await _start(client, org, c["id"], org.owner)).json()["workflow_run_id"]
    await run_worker()
    # the failed attempt schedules attempt 2 with a backoff; make it due now
    superuser_conn.execute("UPDATE procrastinate_jobs SET scheduled_at = now() WHERE status = 'todo'")
    await run_worker()
    run = await _run(client, org, run_id, org.owner)
    attempts = [(s["step_key"], s["attempt"], s["status"]) for s in run["steps"] if s["step_key"] == "summarize"]
    assert attempts == [("summarize", 1, "failed"), ("summarize", 2, "succeeded")], attempts
    assert run["status"] == "waiting"


async def test_cancel_waiting_run(client, new_org, run_worker) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    c = await create_client(client, org)
    run_id = (await _start(client, org, c["id"], org.owner)).json()["workflow_run_id"]
    await run_worker()
    r = await client.post(f"/v1/organizations/{org.id}/workflow-runs/{run_id}/cancel", headers=org.owner.headers)
    assert r.status_code == 202
    run = await _run(client, org, run_id, org.owner)
    assert run["status"] == "cancelled"
    r = await client.post(
        f"/v1/organizations/{org.id}/workflow-runs/{run_id}/signal",
        json={"step_key": "await_ack"},
        headers=org.owner.headers,
    )
    assert r.status_code == 409


async def test_duplicate_job_delivery_does_not_double_advance(client, new_org, run_worker, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    from adpilot.core.tenancy import Actor, TenantContext, bind_context
    from adpilot.workflows.engine.engine import execute_step

    org = await new_org()
    c = await create_client(client, org)
    run_id = (await _start(client, org, c["id"], org.owner)).json()["workflow_run_id"]
    await run_worker()
    gather_step = superuser_conn.execute(
        "SELECT id FROM app.workflow_steps WHERE run_id = %s AND step_key = 'gather'", (run_id,)
    ).fetchone()[0]
    with bind_context(TenantContext(uuid.UUID(org.id), Actor.system())):
        await execute_step(gather_step)  # re-delivery of an already finished step
    count = superuser_conn.execute(
        "SELECT count(*) FROM app.workflow_steps WHERE run_id = %s AND step_key = 'summarize'", (run_id,)
    ).fetchone()[0]
    assert count == 1


async def test_job_for_wrong_tenant_fails_closed(client, new_org, run_worker, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    import pytest

    from adpilot.core.errors import NotFound
    from adpilot.core.tenancy import Actor, TenantContext, bind_context
    from adpilot.workflows.engine.engine import execute_step

    org_a, org_b = await new_org(), await new_org()
    c = await create_client(client, org_a)
    run_id = (await _start(client, org_a, c["id"], org_a.owner)).json()["workflow_run_id"]
    step_id = superuser_conn.execute("SELECT id FROM app.workflow_steps WHERE run_id = %s", (run_id,)).fetchone()[0]
    with bind_context(TenantContext(uuid.UUID(org_b.id), Actor.system())), pytest.raises(NotFound):
        await execute_step(step_id)


async def test_client_viewer_cannot_start_but_can_read(client, new_org, make_user) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    c = await create_client(client, org)
    viewer = make_user()
    viewer_id = await add_member(client, org, viewer)
    r = await client.put(
        f"/v1/organizations/{org.id}/clients/{c['id']}/members",
        json={"user_id": viewer_id, "role": "client_viewer"},
        headers=org.owner.headers,
    )
    assert r.status_code == 204
    assert (await _start(client, org, c["id"], viewer)).status_code == 403
    run_id = (await _start(client, org, c["id"], org.owner)).json()["workflow_run_id"]
    assert (
        await client.get(f"/v1/organizations/{org.id}/workflow-runs/{run_id}", headers=viewer.headers)
    ).status_code == 200
