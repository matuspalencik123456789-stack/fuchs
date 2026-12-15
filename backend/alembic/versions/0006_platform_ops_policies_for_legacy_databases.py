"""Forward fix: platform-ops RLS policies on databases created by the original 0001.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-30

History (both versions of 0001 are published, so neither is edited again):
* a22f045 — original 0001 relied on BYPASSRLS for `adpilot_platform_ops` and created no
  `platform_ops_all` policies. It cannot run on Amazon RDS (BYPASSRLS is not grantable there).
* caef4ec — 0001 was edited in place (ADR-0019) to create `platform_ops_all` on every RLS table.

Databases that applied the original 0001 therefore lack the policies, and once their ops role
loses BYPASSRLS every SECURITY DEFINER function (e.g. app.resolve_user) fails with an RLS
violation. This migration creates the policy wherever it is missing; on databases created
with the current 0001 it is a no-op. Verified by tests/integration/test_migration_paths.py
(legacy upgrade path vs fresh database: identical schema, policies, grants and seed data).

Operator note for such legacy LOCAL databases: the cluster role must also lose BYPASSRLS
(`ALTER ROLE adpilot_platform_ops NOBYPASSRLS;` as superuser) — infra/db/bootstrap.sql refuses
to run while any ADPILOT role has it. Role attributes are cluster-level, not migration state.
"""

from __future__ import annotations

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

OPS = "adpilot_platform_ops"


def upgrade() -> None:
    op.execute(
        f"""
    DO $$ DECLARE t record; BEGIN
        FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p') AND c.relrowsecurity
                    AND NOT c.relispartition
                    AND NOT EXISTS (SELECT 1 FROM pg_policy p
                                     WHERE p.polrelid = c.oid AND p.polname = 'platform_ops_all')
        LOOP
            EXECUTE format('CREATE POLICY platform_ops_all ON app.%I TO {OPS} USING (true) WITH CHECK (true)',
                           t.relname);
        END LOOP;
    END $$;
    """
    )


def downgrade() -> None:
    # Intentionally a no-op: the policies are part of the current 0001 on fresh databases, so
    # dropping them here would break those databases. Nothing to undo safely.
    pass
