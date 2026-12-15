"""/readyz semantics: unavailable DB, missing schema, pending migrations, ready (and DB ahead)."""

from __future__ import annotations

import os
from typing import Any

import httpx
import psycopg
import pytest

from adpilot.core.db import Database
from adpilot.core.readiness import CodeRevisions, check_readiness, code_revisions


def _app_url(db: str, host_port: str | None = None) -> str:
    admin = os.environ["ADP_TEST_ADMIN_URL"]
    hostport = host_port or admin.split("@", 1)[1].split("/", 1)[0]
    return f"postgresql+psycopg://adpilot_app:app@{hostport}/{db}"


async def test_ready_when_database_is_at_code_head(client: httpx.AsyncClient) -> None:
    r = await client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "schema": "current"}


async def test_database_unavailable() -> None:
    db = Database(url=_app_url("adpilot_test", host_port="127.0.0.1:1"))  # nothing listens on port 1
    try:
        result = await check_readiness(db)
    finally:
        await db.dispose()
    assert (result.status, result.http_status) == ("database_unavailable", 503)


async def test_schema_missing_on_an_empty_database(database: str) -> None:
    empty = f"{database}_readyz_empty"
    admin = os.environ["ADP_TEST_ADMIN_URL"]
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{empty}"')
        conn.execute(f'CREATE DATABASE "{empty}"')
    db = Database(url=_app_url(empty))
    try:
        result = await check_readiness(db)
    finally:
        await db.dispose()
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{empty}" WITH (FORCE)')
    assert (result.status, result.http_status) == ("schema_missing", 503)


async def test_migrations_pending_when_database_is_behind_code(
    client: httpx.AsyncClient, superuser_conn: psycopg.Connection[Any]
) -> None:
    head = code_revisions().head
    superuser_conn.execute("UPDATE public.alembic_version SET version_num = '0004'")
    try:
        r = await client.get("/readyz")
    finally:
        superuser_conn.execute("UPDATE public.alembic_version SET version_num = %s", (head,))
    assert r.status_code == 503
    assert r.json() == {"status": "migrations_pending", "schema": "behind"}


async def test_database_ahead_of_code_stays_ready(database: str) -> None:
    # A newer release migrated the DB first (expand/contract): running tasks keep serving.
    current = code_revisions()
    older_code = CodeRevisions(head="0004", known=current.known - {current.head})
    db = Database(url=_app_url(database))
    try:
        result = await check_readiness(db, older_code)
    finally:
        await db.dispose()
    assert (result.status, result.http_status, result.schema) == ("ready", 200, "ahead")


@pytest.mark.parametrize("status", ["database_unavailable", "schema_missing", "migrations_pending"])
def test_not_ready_bodies_never_leak_details(status: str) -> None:
    from adpilot.core.readiness import Readiness

    assert set(Readiness(status, 503).body()) == {"status"}
