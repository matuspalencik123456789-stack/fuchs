"""M1 step 3 against real Redis + Postgres: atomic spend reservation under concurrency, seeding
from and reconciling with the `llm_calls` ledger, and an agent run writing the ledger."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import os
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import redis.asyncio as aioredis

from adpilot.ai.agents.demo_brief import DEMO_BRIEF_AGENT, BriefRequest, demo_brief_script
from adpilot.ai.model_router.budget import Pricing, SpendGuard, SpendLimitExceeded, month_key
from adpilot.ai.model_router.config import get_fake_provider, get_router, load_settled_spend
from adpilot.ai.model_router.router import CandidateInfo, Route
from adpilot.ai.model_router.tasks import reconcile_spend
from adpilot.ai.runtime_adk.runtime import run_agent
from adpilot.core.tenancy import Actor, TenantContext, bind_context

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "set_ai_processing_flags.py"
_spec = importlib.util.spec_from_file_location("set_ai_processing_flags_spend", _SCRIPT)
assert _spec and _spec.loader
flags_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(flags_cli)


@pytest.fixture
async def redis_client() -> AsyncIterator[Any]:
    client = aioredis.from_url(os.environ["ADP_REDIS_URL"])
    try:
        await client.ping()
    except Exception:  # noqa: BLE001
        if os.environ.get("ADP_TEST_REQUIRE_DB") == "1":
            pytest.fail("Redis not available but ADP_TEST_REQUIRE_DB=1")
        pytest.skip("Redis not available (set ADP_TEST_REDIS_URL)")
    await client.flushdb()
    yield client
    await client.aclose()


def _ops_url() -> str:
    host, port, db = os.environ["ADP_TEST_PG_HOST"], os.environ["ADP_TEST_PG_PORT"], os.environ["ADP_TEST_DB_NAME"]
    return f"postgresql://adpilot_platform_ops:ops@{host}:{port}/{db}"


async def _zero(org: uuid.UUID, month: str) -> int:
    return 0


# ------------------------------------------------------------------ guard alone
async def test_parallel_reservations_never_overspend(redis_client) -> None:  # type: ignore[no-untyped-def]
    guard = SpendGuard(redis=redis_client, load_spent=_zero)
    org = uuid.uuid4()

    async def one() -> bool:
        try:
            await guard.reserve(org, amount=10, limit=95)
            return True
        except SpendLimitExceeded:
            return False

    results = await asyncio.gather(*(one() for _ in range(20)))
    assert results.count(True) == 9  # 9 × 10 ≤ 95 < 10 × 10
    assert await guard.snapshot(org, month_key()) == (0, 90)


async def test_settle_moves_reservation_to_spent_and_frees_headroom(redis_client) -> None:  # type: ignore[no-untyped-def]
    guard = SpendGuard(redis=redis_client, load_spent=_zero)
    org = uuid.uuid4()
    r1 = await guard.reserve(org, amount=60, limit=100)
    with pytest.raises(SpendLimitExceeded):
        await guard.reserve(org, amount=50, limit=100)
    await guard.settle(r1, actual=20)
    assert await guard.snapshot(org, month_key()) == (20, 0)
    await guard.reserve(org, amount=80, limit=100)  # 20 + 80 ≤ 100
    await guard.settle(r1, actual=5)  # settling twice only adds the cost, never frees twice
    assert await guard.snapshot(org, month_key()) == (25, 80)


async def test_cold_cache_is_seeded_from_the_ledger_loader(redis_client) -> None:  # type: ignore[no-untyped-def]
    async def fifty(org: uuid.UUID, month: str) -> int:
        return 50

    guard = SpendGuard(redis=redis_client, load_spent=fifty)
    org = uuid.uuid4()
    with pytest.raises(SpendLimitExceeded):
        await guard.reserve(org, amount=60, limit=100)
    await guard.reserve(org, amount=50, limit=100)
    assert await guard.snapshot(org, month_key()) == (50, 50)


async def test_reconcile_rewrites_spent_and_drops_stale_reservations(redis_client) -> None:  # type: ignore[no-untyped-def]
    org = uuid.uuid4()
    old = SpendGuard(redis=redis_client, load_spent=_zero, clock=lambda: time.time() - 3600)
    await old.reserve(org, amount=40, limit=1000)  # left behind by a "crashed worker" an hour ago
    fresh = SpendGuard(redis=redis_client, load_spent=_zero)
    await fresh.reserve(org, amount=7, limit=1000)
    outstanding = await fresh.reconcile(org, month_key(), spent=123)
    assert outstanding == 7
    assert await fresh.snapshot(org, month_key()) == (123, 7)


# ----------------------------------------------------- end to end with the ledger
PRICE = Pricing(input_per_mtok=1_000_000, output_per_mtok=2_000_000)  # 1 µUSD/token in, 2 out


async def test_agent_run_writes_ledger_and_settles_spend(new_org, superuser_conn, redis_client) -> None:  # type: ignore[no-untyped-def]
    org = await new_org()
    flags_cli.set_flags(
        _ops_url(), org.id, operator="ci", reason="spend test", ai_monthly_spend_limit_micros_usd=1_000_000
    )
    provider = get_fake_provider()
    provider.register("priced", demo_brief_script)
    route = Route(
        "demo_brief",
        ("fake/priced",),
        info={"fake/priced": CandidateInfo(pricing=PRICE, max_output_tokens=1000)},
    )
    guard = SpendGuard(redis=redis_client, load_spent=load_settled_spend)
    router = dataclasses.replace(get_router(), routes={"demo_brief": route}, spend=guard)
    org_id = uuid.UUID(org.id)

    with bind_context(TenantContext(organization_id=org_id, actor=Actor.system())):
        result = await run_agent(DEMO_BRIEF_AGENT, BriefRequest(client_name="Acme"), router=router)

    rows = superuser_conn.execute(
        "SELECT status, tokens_in, tokens_out, cost_micros_usd, data_classification FROM app.llm_calls "
        "WHERE agent_run_id = %s ORDER BY created_at",
        (result.agent_run_id,),
    ).fetchall()
    # tool call (5 in / 5 out) then the brief (120 in / 60 out), priced exactly
    assert rows == [("ok", 5, 5, 15, "customer"), ("ok", 120, 60, 240, "customer")]
    run = superuser_conn.execute(
        "SELECT cost_micros_usd, tokens_in, tokens_out FROM app.agent_runs WHERE id = %s", (result.agent_run_id,)
    ).fetchone()
    assert run == (255, 125, 65)
    assert await guard.snapshot(org_id, month_key()) == (255, 0)

    # Limit lowered below spent + the next estimate → refused before the provider, recorded in the ledger.
    flags_cli.set_flags(_ops_url(), org.id, operator="ci", reason="spend test", ai_monthly_spend_limit_micros_usd=300)
    calls_before = len(provider.calls)
    with bind_context(TenantContext(organization_id=org_id, actor=Actor.system())), pytest.raises(SpendLimitExceeded):
        await run_agent(DEMO_BRIEF_AGENT, BriefRequest(client_name="Acme"), router=router)
    assert len(provider.calls) == calls_before
    statuses = superuser_conn.execute(
        "SELECT status FROM app.llm_calls WHERE organization_id = %s ORDER BY created_at", (org.id,)
    ).fetchall()
    assert statuses[-1] == ("spend_limit",)

    # Nightly reconciliation trusts the ledger: corrupt the cache, reconcile, it is back to 255.
    await redis_client.set(f"adp:ai_spend:{org_id}:{month_key()}:spent", 999_999)
    assert await reconcile_spend(datetime.now(UTC)) >= 1
    assert (await guard.snapshot(org_id, month_key()))[0] == 255


async def test_app_role_cannot_rewrite_the_ledger(new_org, superuser_conn) -> None:  # type: ignore[no-untyped-def]
    import psycopg

    org = await new_org()
    host, port, db = os.environ["ADP_TEST_PG_HOST"], os.environ["ADP_TEST_PG_PORT"], os.environ["ADP_TEST_DB_NAME"]
    with psycopg.connect(f"postgresql://adpilot_app:app@{host}:{port}/{db}", autocommit=True) as conn:
        conn.execute("SELECT set_config('app.org_id', %s, false)", (org.id,))
        conn.execute(
            "INSERT INTO app.llm_calls (id, organization_id, task, provider, model, status, data_classification,"
            " cost_micros_usd) VALUES (%s, %s, 't', 'fake', 'm', 'ok', 'customer', 10)",
            (str(uuid.uuid4()), org.id),
        )
        for statement in ("UPDATE app.llm_calls SET cost_micros_usd = 0", "DELETE FROM app.llm_calls"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
