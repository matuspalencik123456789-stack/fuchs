"""AI data-classification flags on organizations (ADR-0020, M1 step 1).

* `is_test_fixture` — the organization holds only synthetic / controlled test data. The agent
  runtime classifies its model calls as `controlled_test` instead of `customer`.
* `ai_external_processing_approved` — the agency accepted the AI processing terms (Q-08). Needed,
  together with ADP_AI_EXTERNAL_PROVIDERS=customer-data, before customer data may reach an
  external model provider.

Both flags are platform-operator-only. The runtime role (adpilot_app) has table-level UPDATE on
organizations, so a column grant cannot exclude them; a trigger enforces it instead, for INSERT
and UPDATE, whatever code path or SQL client makes the change:
* only members of adpilot_platform_ops may set a flag (a new org may only start with both false);
* the transaction must name the operator and a reason (`app.platform_operator`,
  `app.change_reason`, set with set_config(..., true));
* every change writes an `organization.ai_processing_flags_changed` audit entry in the same
  transaction (hash-chained like every other entry).
Operators use backend/scripts/set_ai_processing_flags.py.
"""

from __future__ import annotations

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

OPS = "adpilot_platform_ops"


def upgrade() -> None:
    op.execute(
        f"""
    ALTER TABLE app.organizations
        ADD COLUMN IF NOT EXISTS is_test_fixture boolean NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS ai_external_processing_approved boolean NOT NULL DEFAULT false;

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
        IF NOT pg_has_role(current_user, '{OPS}', 'MEMBER') THEN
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

    DROP TRIGGER IF EXISTS trg_organizations_ai_processing_flags ON app.organizations;
    -- AFTER: the audit row references the organization, which must exist for an INSERT.
    -- An exception in an AFTER ROW trigger still aborts the statement.
    CREATE TRIGGER trg_organizations_ai_processing_flags
        AFTER INSERT OR UPDATE OF is_test_fixture, ai_external_processing_approved ON app.organizations
        FOR EACH ROW EXECUTE FUNCTION app.guard_ai_processing_flags();
    """
    )


def downgrade() -> None:
    op.execute(
        """
    DROP TRIGGER IF EXISTS trg_organizations_ai_processing_flags ON app.organizations;
    DROP FUNCTION IF EXISTS app.guard_ai_processing_flags();
    ALTER TABLE app.organizations
        DROP COLUMN IF EXISTS ai_external_processing_approved,
        DROP COLUMN IF EXISTS is_test_fixture;
    """
    )
