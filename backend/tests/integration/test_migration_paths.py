"""Migration immutability: a database created by the ORIGINAL migration 0001 (commit a22f045,
which relied on BYPASSRLS) must converge on exactly the same schema, policies, grants and seed
data as a fresh database once `alembic upgrade head` runs with the current code (fix: 0006).

Needs a PostgreSQL superuser in ADP_TEST_ADMIN_URL (true locally and in CI): the legacy path
temporarily grants BYPASSRLS to the cluster role, as the old bootstrap did, and always removes it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psycopg
import pytest

BACKEND = Path(__file__).resolve().parents[2]
LEGACY_0001 = BACKEND / "tests" / "fixtures" / "legacy_migrations" / "0001_baseline.a22f045.py.legacy"
LEGACY_REVISIONS = ("0001", "0002", "0003", "0004")  # what existed before the ADR-0019 edit

SNAPSHOT_QUERIES: dict[str, str] = {
    "columns": """SELECT table_schema, table_name, column_name, data_type, is_nullable, column_default
                    FROM information_schema.columns WHERE table_schema IN ('app', 'public')
                   ORDER BY 1, 2, 3""",
    "rls": """SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c
               JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p')
              ORDER BY 1""",
    "policies": """SELECT tablename, policyname, permissive, roles::text, cmd, qual, with_check
                     FROM pg_policies WHERE schemaname = 'app' ORDER BY 1, 2""",
    "constraints": """SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint
                       WHERE connamespace IN ('app'::regnamespace, 'public'::regnamespace) ORDER BY 1, 2""",
    "indexes": """SELECT schemaname, tablename, indexname, indexdef FROM pg_indexes
                   WHERE schemaname IN ('app', 'public') ORDER BY 1, 2, 3""",
    "functions": """SELECT p.proname, pg_get_function_identity_arguments(p.oid), pg_get_userbyid(p.proowner),
                           p.prosecdef, p.proconfig::text, md5(p.prosrc), p.proacl::text
                      FROM pg_proc p WHERE p.pronamespace = 'app'::regnamespace ORDER BY 1, 2""",
    "table_grants": """SELECT table_schema, table_name, grantee, privilege_type FROM information_schema.role_table_grants
                        WHERE table_schema IN ('app', 'public') ORDER BY 1, 2, 3, 4""",
    "triggers": """SELECT event_object_table, trigger_name, action_timing, event_manipulation, action_statement
                     FROM information_schema.triggers WHERE trigger_schema = 'app' ORDER BY 1, 2, 4""",
    "seed_roles": "SELECT id::text, organization_id::text, key, scope, is_system FROM app.roles ORDER BY id",
    "seed_permissions": "SELECT role_id::text, permission FROM app.role_permissions ORDER BY 1, 2",
    "alembic": "SELECT version_num FROM public.alembic_version",
}


def _url(db: str, user: str = "postgres", password: str = "postgres") -> str:
    admin = os.environ["ADP_TEST_ADMIN_URL"]
    hostport = admin.split("@", 1)[1].split("/", 1)[0]
    return f"postgresql://{user}:{password}@{hostport}/{db}"


def snapshot(db: str) -> dict[str, list[tuple[Any, ...]]]:
    with psycopg.connect(_url(db)) as conn:
        return {name: conn.execute(sql).fetchall() for name, sql in SNAPSHOT_QUERIES.items()}


def _alembic(tree: Path, db: str) -> None:
    env = {
        **os.environ,
        "ADP_DB_MIGRATOR_URL": _url(db, "adpilot_migrator", "migrator").replace(
            "postgresql://", "postgresql+psycopg://", 1
        ),
        "PYTHONPATH": str(BACKEND / "src"),
    }
    result = subprocess.run(
        ["uv", "run", "--no-sync", "--project", str(BACKEND), "alembic", "upgrade", "head"],
        cwd=tree,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr[-3000:]


def _legacy_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "legacy"
    (tree / "alembic" / "versions").mkdir(parents=True)
    shutil.copy(BACKEND / "alembic.ini", tree / "alembic.ini")
    for name in ("env.py", "script.py.mako"):
        shutil.copy(BACKEND / "alembic" / name, tree / "alembic" / name)
    shutil.copytree(BACKEND / "alembic" / "sql", tree / "alembic" / "sql")
    for f in (BACKEND / "alembic" / "versions").glob("*.py"):
        if f.name[:4] in LEGACY_REVISIONS[1:]:
            shutil.copy(f, tree / "alembic" / "versions" / f.name)
    shutil.copy(LEGACY_0001, tree / "alembic" / "versions" / "0001_baseline.py")
    return tree


@pytest.fixture
def legacy_database(database: str, tmp_path: Path) -> Any:
    name = f"{database}_legacy_0001"
    admin = os.environ["ADP_TEST_ADMIN_URL"]
    with psycopg.connect(admin, autocommit=True) as conn:
        if not conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
            pytest.fail("the legacy-path test needs a superuser in ADP_TEST_ADMIN_URL")
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}" OWNER adpilot_migrator')
    with psycopg.connect(_url(name), autocommit=True) as conn:  # same per-database steps as bootstrap.sql
        conn.execute("SET ROLE adpilot_migrator")
        conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        conn.execute("GRANT USAGE, CREATE ON SCHEMA public TO adpilot_migrator")
        conn.execute("GRANT USAGE ON SCHEMA public TO adpilot_app, adpilot_platform_ops")
        conn.execute("CREATE EXTENSION IF NOT EXISTS citext")
    try:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute("ALTER ROLE adpilot_platform_ops BYPASSRLS")  # what the old bootstrap granted
        _alembic(_legacy_tree(tmp_path), name)
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute("ALTER ROLE adpilot_platform_ops NOBYPASSRLS")
    yield name
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_legacy_0001_database_converges_with_fresh_database(database: str, legacy_database: str) -> None:
    before = snapshot(legacy_database)
    assert before["alembic"] == [("0004",)]
    assert not [p for p in before["policies"] if p[1] == "platform_ops_all"], "legacy 0001 had no ops policies"

    _alembic(BACKEND, legacy_database)  # the current code: 0005, 0006

    upgraded, fresh = snapshot(legacy_database), snapshot(database)
    for name in SNAPSHOT_QUERIES:
        assert upgraded[name] == fresh[name], f"{name} differs between upgraded-legacy and fresh database"
    assert len([p for p in upgraded["policies"] if p[1] == "platform_ops_all"]) > 10


def test_ops_role_never_keeps_bypassrls() -> None:
    with psycopg.connect(os.environ["ADP_TEST_ADMIN_URL"]) as conn:
        assert conn.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = 'adpilot_platform_ops'").fetchone() == (
            False,
        )


def test_upgrade_is_idempotent_on_fresh_database(database: str) -> None:
    before = snapshot(database)
    _alembic(BACKEND, database)  # already at head: must change nothing
    assert snapshot(database) == before
