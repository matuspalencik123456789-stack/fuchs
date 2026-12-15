"""Observability and readiness support.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-30

* app.workflow_health_stats(): aggregate-only workflow counts across all tenants for the
  queue-metrics task (SECURITY DEFINER, owned by the platform-ops role which reads tenant
  tables through the `platform_ops_all` policy — ADR-0019). Returns counts, never ids.
* SELECT on alembic_version for the runtime role, so /readyz can compare the database
  revision with the code's Alembic head (read-only; no write privilege).
* Index on procrastinate_events(at) for the per-minute event-window queries.
"""

from __future__ import annotations

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

APP = "adpilot_app"
OPS = "adpilot_platform_ops"


def upgrade() -> None:
    op.execute(
        f"""
    CREATE FUNCTION app.workflow_health_stats(p_window_start timestamptz, p_window_end timestamptz)
    RETURNS TABLE (failed_runs bigint, running_runs bigint, waiting_runs bigint, paused_runs bigint,
                   oldest_running_age_seconds double precision)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
        SELECT count(*) FILTER (WHERE status = 'failed' AND finished_at >= p_window_start
                                  AND finished_at < p_window_end),
               count(*) FILTER (WHERE status = 'running'),
               count(*) FILTER (WHERE status = 'waiting'),
               count(*) FILTER (WHERE status = 'paused'),
               coalesce(extract(epoch FROM now() - min(updated_at) FILTER (WHERE status = 'running')), 0)::float8
          FROM app.workflow_runs
         WHERE p_window_end - p_window_start <= interval '1 day'   -- bounded work per call
    $$;
    ALTER FUNCTION app.workflow_health_stats(timestamptz, timestamptz) OWNER TO {OPS};
    REVOKE ALL ON FUNCTION app.workflow_health_stats(timestamptz, timestamptz) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION app.workflow_health_stats(timestamptz, timestamptz) TO {APP};

    GRANT SELECT ON public.alembic_version TO {APP};

    CREATE INDEX procrastinate_events_at_idx ON procrastinate_events (at);
    """
    )


def downgrade() -> None:
    op.execute(
        f"""
    DROP INDEX IF EXISTS procrastinate_events_at_idx;
    REVOKE SELECT ON public.alembic_version FROM {APP};
    DROP FUNCTION app.workflow_health_stats(timestamptz, timestamptz);
    """
    )
