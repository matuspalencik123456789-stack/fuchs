"""ADR-0020 end to end: platform-operator-only flags (DB trigger + audit), and the gate refusing a
normal organization's agent run while letting a test-fixture organization through (redacted)."""

from __future__ import annotations

import importlib.util
import os
import uuid
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from adpilot.ai.agents.demo_brief import register_fake_scripts
from adpilot.ai.model_router.providers.fake import FakeProvider
from adpilot.ai.model_router.router import ModelRouter, Route
from adpilot.core.config import AiExternalProviders
from adpilot.workflows.definitions import demo_client_brief
from tests.integration.conftest import create_client

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "set_ai_processing_flags.py"
_spec = importlib.util.spec_from_file_location("set_ai_processing_flags", _SCRIPT)
assert _spec and _spec.loader
flags_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(flags_cli)

ACTION = "organization.ai_processing_flags_changed"


def _url(user: str, password: str) -> str:
    host, port, db = os.environ["ADP_TEST_PG_HOST"], os.environ["ADP_TEST_PG_PORT"], os.environ["ADP_TEST_DB_NAME"]
    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


@pytest.fixture
def ops_url(database: str) -> str:
    return _url("adpilot_platform_ops", "ops")


@pytest.fixture
def app_url(database: str) -> str:
    return _url("adpilot_app", "app")


def _flags(conn: psycopg.Connection[Any], org_id: str) -> tuple[bool, bool]:
    row = conn.execute(
        "SELECT is_test_fixture, ai_external_processing_approved FROM app.organizations WHERE id = %s", (org_id,)
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def _audit(conn: psycopg.Connection[Any], org_id: str) -> list[tuple[Any, ...]]:
    return conn.execute(
        "SELECT actor_type, before, after FROM app.audit_logs WHERE organization_id = %s AND action = %s ORDER BY seq",
        (org_id, ACTION),
    ).fetchall()


def _chain_ok(conn: psycopg.Connection[Any], org_id: str) -> bool:
    row = conn.execute(
        """
        SELECT bool_and(ok) FROM (
          SELECT hash = sha256(prev_hash || convert_to(app.audit_canonical(a), 'UTF8'))
                 AND prev_hash = coalesce(lag(hash) OVER (ORDER BY seq), '\\x'::bytea) AS ok
            FROM app.audit_logs a WHERE organization_id = %s
        ) s
        """,
        (org_id,),
    ).fetchone()
    return bool(row and row[0])


# ------------------------------------------------------------------ flag control
async def test_runtime_role_cannot_set_flags_even_when_naming_an_operator(new_org, app_url, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    with psycopg.connect(app_url, autocommit=True) as conn:
        for key, value in (("app.org_id", org.id), ("app.platform_operator", "me"), ("app.change_reason", "x")):
            conn.execute("SELECT set_config(%s, %s, false)", (key, value))
        # The row is visible and writable to the app role: the refusal below is the trigger, not RLS.
        assert conn.execute("UPDATE app.organizations SET name = name WHERE id = %s", (org.id,)).rowcount == 1
        for column in ("is_test_fixture", "ai_external_processing_approved"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"UPDATE app.organizations SET {column} = true WHERE id = %s", (org.id,))
        new_id = str(uuid.uuid4())
        conn.execute("SELECT set_config('app.org_id', %s, false)", (new_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO app.organizations (id, slug, name, is_test_fixture) VALUES (%s, %s, 'X', true)",
                (new_id, f"fx-{new_id[:8]}"),
            )
    assert _flags(superuser_conn, org.id) == (False, False)
    assert _audit(superuser_conn, org.id) == []


async def test_operator_must_name_themselves_and_a_reason(new_org, ops_url, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    with psycopg.connect(ops_url, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE app.organizations SET is_test_fixture = true WHERE id = %s", (org.id,))
        conn.execute("SELECT set_config('app.platform_operator', 'jane', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):  # reason still missing
            conn.execute("UPDATE app.organizations SET is_test_fixture = true WHERE id = %s", (org.id,))
    assert _flags(superuser_conn, org.id) == (False, False)


async def test_script_sets_flags_with_hash_chained_audit(new_org, ops_url, app_url, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    result = flags_cli.set_flags(
        ops_url, org.id, operator="jane (platform ops)", reason="M1 eval fixture", is_test_fixture=True
    )
    none = {"ai_monthly_spend_limit_micros_usd": None}
    assert result["before"] == {"is_test_fixture": False, "ai_external_processing_approved": False, **none}
    assert result["after"] == {"is_test_fixture": True, "ai_external_processing_approved": False, **none}
    assert _flags(superuser_conn, org.id) == (True, False)

    slug = superuser_conn.execute("SELECT slug FROM app.organizations WHERE id = %s", (org.id,)).fetchone()[0]
    flags_cli.set_flags(ops_url, slug, operator="jane", reason="undo", is_test_fixture=False)
    assert _flags(superuser_conn, org.id) == (False, False)

    entries = _audit(superuser_conn, org.id)
    assert [e[0] for e in entries] == ["platform_operator", "platform_operator"]
    assert entries[0][1] == {"is_test_fixture": False, "ai_external_processing_approved": False, **none}
    assert entries[0][2] == {
        "is_test_fixture": True,
        "ai_external_processing_approved": False,
        **none,
        "operator": "jane (platform ops)",
        "reason": "M1 eval fixture",
    }
    assert _chain_ok(superuser_conn, org.id)

    # A no-op update writes no audit entry.
    flags_cli.set_flags(ops_url, org.id, operator="jane", reason="no-op", is_test_fixture=False)
    assert len(_audit(superuser_conn, org.id)) == 2

    with pytest.raises(PermissionError):
        flags_cli.set_flags(app_url, org.id, operator="me", reason="x", is_test_fixture=True)
    with pytest.raises(LookupError):
        flags_cli.set_flags(ops_url, "no-such-org", operator="me", reason="x", is_test_fixture=True)
    assert flags_cli.main(["--database-url", app_url, "--org", org.id, "--test-fixture", "true",
                           "--operator", "me", "--reason", "x"]) == 1  # fmt: skip


# ------------------------------------------------------------------ gate in a run
class ExternalFake(FakeProvider):
    name = "ext"
    external = True


async def _start(client: httpx.AsyncClient, org: Any, client_id: str) -> str:
    r = await client.post(
        f"/v1/organizations/{org.id}/clients/{client_id}/workflow-runs",
        json={"definition_key": "demo_client_brief", "input": {"focus": "spring sale"}},
        headers={**org.owner.headers, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert r.status_code == 202, r.text
    return str(r.json()["workflow_run_id"])


async def test_gate_refuses_normal_org_and_admits_fixture_org(  # type: ignore[no-untyped-def]
    client, new_org, run_worker, superuser_conn, ops_url, monkeypatch
) -> None:
    ext = ExternalFake()
    register_fake_scripts(ext)
    router = ModelRouter(
        providers={"ext": ext},
        routes={"demo_brief": Route("demo_brief", ("ext/demo-brief",), timeout_s=30)},
        external_providers=AiExternalProviders.TEST_DATA_ONLY,
    )
    monkeypatch.setattr(demo_client_brief, "get_router", lambda: router)

    org = await new_org()
    c = await create_client(client, org, website_url="https://shop.example/landing?ref=jane@shop.example&id=42")

    # Normal org → customer data → refused before any provider call, once, without retries.
    run_id = await _start(client, org, c["id"])
    await run_worker()
    steps = superuser_conn.execute(
        "SELECT attempt, status, error->>'type' FROM app.workflow_steps WHERE run_id = %s AND step_key = 'summarize'",
        (run_id,),
    ).fetchall()
    assert steps == [(1, "failed", "ExternalProcessingNotPermitted")]
    run = superuser_conn.execute("SELECT status FROM app.workflow_runs WHERE id = %s", (run_id,)).fetchone()
    assert run == ("failed",)
    agent = superuser_conn.execute("SELECT status FROM app.agent_runs WHERE workflow_run_id = %s", (run_id,)).fetchone()
    assert agent == ("failed",)
    assert ext.calls == []

    # Same org flagged as a test fixture by an operator → controlled_test → allowed, redacted.
    flags_cli.set_flags(ops_url, org.id, operator="ci", reason="gate integration test", is_test_fixture=True)
    run_id = await _start(client, org, c["id"])
    await run_worker()
    run = superuser_conn.execute("SELECT status FROM app.workflow_runs WHERE id = %s", (run_id,)).fetchone()
    assert run == ("waiting",)  # summarize succeeded; the run waits for the human ack
    assert ext.calls, "the external provider was called"
    sent = " ".join(p.text for _, req in ext.calls for content in req.contents for p in content.parts or [] if p.text)
    assert "https://shop.example/landing" in sent
    assert "ref=" not in sent and "jane@shop.example" not in sent
