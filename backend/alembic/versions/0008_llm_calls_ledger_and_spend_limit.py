"""LLM call ledger and per-org monthly AI spend limit (M1 step 3, AI_MODEL_ROUTING.md §7).

* `app.llm_calls` — one row per model attempt (including failed, refused and skipped-by-limit
  attempts, at cost 0). Tenant table, partitioned by month, append-only for the runtime role
  (billing evidence, 24-month retention). Cost in integer USD micros from registry prices.
* `organizations.ai_monthly_spend_limit_micros_usd` — NULL = the environment default
  (ADP_AI_DEFAULT_MONTHLY_SPEND_LIMIT_MICROS_USD). Platform-operator-only and audited, through the
  same trigger as the ADR-0020 flags (migration 0007), extended here.
* `app.ai_spend_by_org(from, to)` — per-org settled spend for the nightly Redis reconciliation.
  SECURITY DEFINER owned by the ops role (cross-tenant aggregate); returns org ids and sums only.
"""

from __future__ import annotations

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

APP = "adpilot_app"
OPS = "adpilot_platform_ops"


def upgrade() -> None:
    op.execute(
        f"""
    CREATE TABLE IF NOT EXISTS app.llm_calls (
        id uuid NOT NULL,
        organization_id uuid NOT NULL REFERENCES app.organizations(id) ON DELETE CASCADE,
        created_at timestamptz NOT NULL DEFAULT now(),
        agent_run_id uuid,
        workflow_run_id uuid,
        task text NOT NULL,
        provider text NOT NULL,
        model text NOT NULL,
        attempt integer NOT NULL DEFAULT 1 CHECK (attempt >= 1),
        status text NOT NULL CHECK (status IN (
            'ok','transient_error','auth_error','context_too_long','invalid_request','content_filtered',
            'refused','circuit_open','cancelled','spend_limit','run_budget')),
        error_type text,
        fallback_of text,
        data_classification text NOT NULL CHECK (data_classification IN ('synthetic','controlled_test','customer')),
        tokens_in integer NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
        tokens_out integer NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
        tokens_cached integer NOT NULL DEFAULT 0 CHECK (tokens_cached >= 0),
        cost_micros_usd bigint NOT NULL DEFAULT 0 CHECK (cost_micros_usd >= 0),
        latency_ms integer NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
        PRIMARY KEY (organization_id, created_at, id)
    ) PARTITION BY RANGE (created_at);
    CREATE INDEX IF NOT EXISTS ix_llm_calls_agent_run ON app.llm_calls (organization_id, agent_run_id);
    SELECT app.ensure_monthly_partitions('llm_calls', date '2026-12-01', 14);
    CREATE TABLE IF NOT EXISTS app.llm_calls_default PARTITION OF app.llm_calls DEFAULT;

    ALTER TABLE app.llm_calls ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app.llm_calls FORCE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS tenant_isolation ON app.llm_calls;
    CREATE POLICY tenant_isolation ON app.llm_calls
        USING (organization_id = app.current_org_id())
        WITH CHECK (organization_id = app.current_org_id());
    DROP POLICY IF EXISTS platform_ops_all ON app.llm_calls;
    CREATE POLICY platform_ops_all ON app.llm_calls TO {OPS} USING (true) WITH CHECK (true);
    GRANT SELECT, INSERT ON app.llm_calls TO {APP};             -- append-only ledger
    GRANT SELECT, INSERT, UPDATE, DELETE ON app.llm_calls TO {OPS};

    ALTER TABLE app.organizations
        ADD COLUMN IF NOT EXISTS ai_monthly_spend_limit_micros_usd bigint
            CHECK (ai_monthly_spend_limit_micros_usd >= 0);

    -- Extend the operator-only guard (0007) to the spend limit.
    CREATE OR REPLACE FUNCTION app.guard_ai_processing_flags() RETURNS trigger
    LANGUAGE plpgsql SET search_path = app, pg_temp AS $$
    DECLARE
        operator text := nullif(current_setting('app.platform_operator', true), '');
        reason text := nullif(current_setting('app.change_reason', true), '');
    BEGIN
        IF TG_OP = 'INSERT' THEN
            IF NOT NEW.is_test_fixture AND NOT NEW.ai_external_processing_approved
               AND NEW.ai_monthly_spend_limit_micros_usd IS NULL THEN
                RETURN NULL;
            END IF;
        ELSIF NEW.is_test_fixture IS NOT DISTINCT FROM OLD.is_test_fixture
              AND NEW.ai_external_processing_approved IS NOT DISTINCT FROM OLD.ai_external_processing_approved
              AND NEW.ai_monthly_spend_limit_micros_usd IS NOT DISTINCT FROM OLD.ai_monthly_spend_limit_micros_usd THEN
            RETURN NULL;
        END IF;
        IF NOT pg_has_role(current_user, '{OPS}', 'MEMBER') THEN
            RAISE EXCEPTION 'AI processing settings of an organization can only be changed by platform operators'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF operator IS NULL OR reason IS NULL THEN
            RAISE EXCEPTION 'set app.platform_operator and app.change_reason before changing AI processing settings'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        INSERT INTO app.audit_logs (id, organization_id, actor_type, action, resource_type, resource_id,
                                    before, after)
        VALUES (gen_random_uuid(), NEW.id, 'platform_operator', 'organization.ai_processing_flags_changed',
                'organization', NEW.id,
                CASE WHEN TG_OP = 'UPDATE' THEN jsonb_build_object(
                    'is_test_fixture', OLD.is_test_fixture,
                    'ai_external_processing_approved', OLD.ai_external_processing_approved,
                    'ai_monthly_spend_limit_micros_usd', OLD.ai_monthly_spend_limit_micros_usd) END,
                jsonb_build_object(
                    'is_test_fixture', NEW.is_test_fixture,
                    'ai_external_processing_approved', NEW.ai_external_processing_approved,
                    'ai_monthly_spend_limit_micros_usd', NEW.ai_monthly_spend_limit_micros_usd,
                    'operator', operator,
                    'reason', reason));
        RETURN NULL;
    END $$;
    DROP TRIGGER IF EXISTS trg_organizations_ai_processing_flags ON app.organizations;
    CREATE TRIGGER trg_organizations_ai_processing_flags
        AFTER INSERT OR UPDATE OF is_test_fixture, ai_external_processing_approved, ai_monthly_spend_limit_micros_usd
        ON app.organizations
        FOR EACH ROW EXECUTE FUNCTION app.guard_ai_processing_flags();

    CREATE OR REPLACE FUNCTION app.ai_spend_by_org(p_from timestamptz, p_to timestamptz)
    RETURNS TABLE (organization_id uuid, spent_micros_usd bigint)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
        SELECT c.organization_id, sum(c.cost_micros_usd)::bigint
          FROM app.llm_calls c
         WHERE c.created_at >= p_from AND c.created_at < p_to
         GROUP BY c.organization_id
    $$;
    ALTER FUNCTION app.ai_spend_by_org(timestamptz, timestamptz) OWNER TO {OPS};
    REVOKE ALL ON FUNCTION app.ai_spend_by_org(timestamptz, timestamptz) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION app.ai_spend_by_org(timestamptz, timestamptz) TO {APP};
    """
    )


def downgrade() -> None:
    op.execute(
        """
    DROP FUNCTION IF EXISTS app.ai_spend_by_org(timestamptz, timestamptz);
    DROP TRIGGER IF EXISTS trg_organizations_ai_processing_flags ON app.organizations;
    ALTER TABLE app.organizations DROP COLUMN IF EXISTS ai_monthly_spend_limit_micros_usd;
    CREATE OR REPLACE FUNCTION app.guard_ai_processing_flags() RETURNS trigger
    LANGUAGE plpgsql SET search_path = app, pg_temp AS $$
    DECLARE
        operator text := nullif(current_setting('app.platform_operator', true), '');
        reason text := nullif(current_setting('app.change_reason', true), '');
    BEGIN
        IF TG_OP = 'INSERT' THEN
            IF NOT NEW.is_test_fixture AND NOT NEW.ai_external_processing_approved THEN
                RETURN NULL;
            END IF;
        ELSIF NEW.is_test_fixture IS NOT DISTINCT FROM OLD.is_test_fixture
              AND NEW.ai_external_processing_approved IS NOT DISTINCT FROM OLD.ai_external_processing_approved THEN
            RETURN NULL;
        END IF;
        IF NOT pg_has_role(current_user, 'adpilot_platform_ops', 'MEMBER') THEN
            RAISE EXCEPTION 'AI processing flags of an organization can only be changed by platform operators'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF operator IS NULL OR reason IS NULL THEN
            RAISE EXCEPTION 'set app.platform_operator and app.change_reason before changing AI processing flags'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        INSERT INTO app.audit_logs (id, organization_id, actor_type, action, resource_type, resource_id,
                                    before, after)
        VALUES (gen_random_uuid(), NEW.id, 'platform_operator', 'organization.ai_processing_flags_changed',
                'organization', NEW.id,
                CASE WHEN TG_OP = 'UPDATE' THEN jsonb_build_object(
                    'is_test_fixture', OLD.is_test_fixture,
                    'ai_external_processing_approved', OLD.ai_external_processing_approved) END,
                jsonb_build_object(
                    'is_test_fixture', NEW.is_test_fixture,
                    'ai_external_processing_approved', NEW.ai_external_processing_approved,
                    'operator', operator,
                    'reason', reason));
        RETURN NULL;
    END $$;
    CREATE TRIGGER trg_organizations_ai_processing_flags
        AFTER INSERT OR UPDATE OF is_test_fixture, ai_external_processing_approved ON app.organizations
        FOR EACH ROW EXECUTE FUNCTION app.guard_ai_processing_flags();
    DROP TABLE IF EXISTS app.llm_calls;
    """
    )
