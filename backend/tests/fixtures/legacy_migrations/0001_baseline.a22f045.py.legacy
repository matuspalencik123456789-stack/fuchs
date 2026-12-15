"""Baseline: schema, roles grants, RLS, tenancy, identity, access, clients, audit, workflows.

Revision ID: 0001
Revises:
Create Date: 2026-11-30

Every tenant table:
  * has organization_id NOT NULL and UNIQUE (organization_id, id);
  * is referenced only through composite FKs (organization_id, <parent>_id);
  * has RLS ENABLED + FORCED with the tenant_isolation policy.
See MULTI_TENANCY.md §3 and tests/integration/test_schema_lint.py.
"""

from __future__ import annotations

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

APP = "adpilot_app"
OPS = "adpilot_platform_ops"

# Literal copy of adpilot.modules.access.catalog.SYSTEM_ROLES at the time of this
# migration (migrations must not import application code). Drift is caught by
# tests/integration/test_access_seed.py.
SYSTEM_ROLES: list[tuple[str, str, str, list[str]]] = [
    (
        "00000000-0000-7000-8000-000000000001",
        "org_owner",
        "org",
        [
            "ad_account.assign",
            "audit.read",
            "billing.manage",
            "billing.read",
            "campaign.approve",
            "campaign.archive",
            "campaign.create",
            "campaign.edit",
            "campaign.pause",
            "campaign.publish",
            "campaign.read",
            "campaign.submit",
            "client.access.manage",
            "client.archive",
            "client.create",
            "client.read",
            "client.update",
            "client_intel.edit",
            "client_intel.read",
            "client_intel.run_analysis",
            "creative.edit",
            "creative.generate",
            "creative.read",
            "integration.manage",
            "integration.read",
            "optimization.approve",
            "optimization.kill_switch",
            "optimization.policy.manage",
            "optimization.read",
            "org.delete",
            "org.manage",
            "org.member.manage",
            "org.member.read",
            "performance.read",
            "report.create",
            "report.read",
            "report.share",
            "strategy.accept",
            "strategy.edit",
            "strategy.read",
        ],
    ),
    (
        "00000000-0000-7000-8000-000000000002",
        "org_admin",
        "org",
        [
            "ad_account.assign",
            "audit.read",
            "billing.manage",
            "billing.read",
            "campaign.approve",
            "campaign.archive",
            "campaign.create",
            "campaign.edit",
            "campaign.pause",
            "campaign.publish",
            "campaign.read",
            "campaign.submit",
            "client.access.manage",
            "client.archive",
            "client.create",
            "client.read",
            "client.update",
            "client_intel.edit",
            "client_intel.read",
            "client_intel.run_analysis",
            "creative.edit",
            "creative.generate",
            "creative.read",
            "integration.manage",
            "integration.read",
            "optimization.approve",
            "optimization.kill_switch",
            "optimization.policy.manage",
            "optimization.read",
            "org.manage",
            "org.member.manage",
            "org.member.read",
            "performance.read",
            "report.create",
            "report.read",
            "report.share",
            "strategy.accept",
            "strategy.edit",
            "strategy.read",
        ],
    ),
    (
        "00000000-0000-7000-8000-000000000003",
        "org_member",
        "org",
        [
            "org.member.read",
        ],
    ),
    (
        "00000000-0000-7000-8000-000000000004",
        "org_billing",
        "org",
        [
            "billing.manage",
            "billing.read",
            "org.member.read",
        ],
    ),
    (
        "00000000-0000-7000-8000-000000000011",
        "client_manager",
        "client",
        [
            "campaign.approve",
            "campaign.archive",
            "campaign.create",
            "campaign.edit",
            "campaign.pause",
            "campaign.publish",
            "campaign.read",
            "campaign.submit",
            "client.access.manage",
            "client.archive",
            "client.read",
            "client.update",
            "client_intel.edit",
            "client_intel.read",
            "client_intel.run_analysis",
            "creative.edit",
            "creative.generate",
            "creative.read",
            "optimization.approve",
            "optimization.kill_switch",
            "optimization.policy.manage",
            "optimization.read",
            "performance.read",
            "report.create",
            "report.read",
            "report.share",
            "strategy.accept",
            "strategy.edit",
            "strategy.read",
        ],
    ),
    (
        "00000000-0000-7000-8000-000000000012",
        "client_editor",
        "client",
        [
            "campaign.create",
            "campaign.edit",
            "campaign.read",
            "campaign.submit",
            "client.read",
            "client_intel.edit",
            "client_intel.read",
            "client_intel.run_analysis",
            "creative.edit",
            "creative.generate",
            "creative.read",
            "optimization.read",
            "performance.read",
            "report.create",
            "report.read",
            "strategy.edit",
            "strategy.read",
        ],
    ),
    (
        "00000000-0000-7000-8000-000000000013",
        "client_viewer",
        "client",
        [
            "campaign.read",
            "client.read",
            "client_intel.read",
            "creative.read",
            "optimization.read",
            "performance.read",
            "report.read",
            "strategy.read",
        ],
    ),
    (
        "00000000-0000-7000-8000-000000000014",
        "client_approver",
        "client",
        [
            "campaign.approve",
            "campaign.read",
            "client.read",
            "report.read",
        ],
    ),
]


def tenant_rls(table: str) -> str:
    return f"""
    ALTER TABLE app.{table} ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app.{table} FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app.{table}
        USING (organization_id = app.current_org_id())
        WITH CHECK (organization_id = app.current_org_id());
    """


def updated_at_trigger(table: str) -> str:
    return f"""
    CREATE TRIGGER trg_{table}_updated_at BEFORE UPDATE ON app.{table}
        FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
    """


def upgrade() -> None:
    op.execute(
        rf"""
    CREATE SCHEMA app;
    GRANT USAGE ON SCHEMA app TO {APP}, {OPS};
    GRANT CREATE ON SCHEMA app TO {OPS};

    -- Context accessors (fail closed: missing setting -> NULL -> no rows match).
    CREATE FUNCTION app.current_org_id() RETURNS uuid
        LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT nullif(current_setting('app.org_id', true), '')::uuid $$;
    CREATE FUNCTION app.current_user_id() RETURNS uuid
        LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$;

    CREATE FUNCTION app.touch_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN NEW.updated_at := now(); RETURN NEW; END $$;

    -- ------------------------------------------------------------------ tenancy
    CREATE TABLE app.organizations (
        id uuid PRIMARY KEY,
        slug citext NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9](?:[a-z0-9-]{{1,48}}[a-z0-9])$'),
        name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
        status text NOT NULL DEFAULT 'active'
            CHECK (status IN ('active','trialing','suspended','pending_deletion','deleted')),
        default_timezone text NOT NULL DEFAULT 'UTC',
        default_currency char(3) NOT NULL DEFAULT 'EUR' CHECK (default_currency ~ '^[A-Z]{{3}}$'),
        data_region text NOT NULL DEFAULT 'eu',
        settings jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        row_version integer NOT NULL DEFAULT 1,
        deletion_requested_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    ALTER TABLE app.organizations ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app.organizations FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app.organizations
        USING (id = app.current_org_id()) WITH CHECK (id = app.current_org_id());

    -- ----------------------------------------------------------------- identity
    CREATE TABLE app.users (
        id uuid PRIMARY KEY,
        email citext NOT NULL,
        email_verified boolean NOT NULL DEFAULT false,
        display_name text NOT NULL DEFAULT '',
        locale text NOT NULL DEFAULT 'en',
        timezone text NOT NULL DEFAULT 'UTC',
        status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','deactivated')),
        last_login_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_users_email ON app.users (email);

    CREATE TABLE app.user_identities (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
        issuer text NOT NULL,
        subject text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (issuer, subject)
    );

    -- ------------------------------------------------------------------- access
    CREATE TABLE app.roles (
        id uuid PRIMARY KEY,
        organization_id uuid REFERENCES app.organizations(id) ON DELETE CASCADE,
        key text NOT NULL,
        name text NOT NULL,
        scope text NOT NULL CHECK (scope IN ('org','client')),
        is_system boolean NOT NULL DEFAULT false,
        created_at timestamptz NOT NULL DEFAULT now(),
        CHECK (is_system = (organization_id IS NULL))
    );
    CREATE UNIQUE INDEX uq_roles_org_key ON app.roles (organization_id, key) NULLS NOT DISTINCT;
    ALTER TABLE app.roles ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app.roles FORCE ROW LEVEL SECURITY;
    CREATE POLICY roles_visible ON app.roles FOR SELECT
        USING (organization_id IS NULL OR organization_id = app.current_org_id());
    CREATE POLICY roles_write ON app.roles FOR ALL
        USING (organization_id = app.current_org_id())
        WITH CHECK (organization_id = app.current_org_id());

    CREATE TABLE app.role_permissions (
        role_id uuid NOT NULL REFERENCES app.roles(id) ON DELETE CASCADE,
        permission text NOT NULL CHECK (permission ~ '^[a-z_]+(\.[a-z_]+)+$'),
        PRIMARY KEY (role_id, permission)
    );
    ALTER TABLE app.role_permissions ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app.role_permissions FORCE ROW LEVEL SECURITY;
    CREATE POLICY role_permissions_visible ON app.role_permissions FOR SELECT
        USING (EXISTS (SELECT 1 FROM app.roles r WHERE r.id = role_id));
    CREATE POLICY role_permissions_write ON app.role_permissions FOR ALL
        USING (EXISTS (SELECT 1 FROM app.roles r WHERE r.id = role_id
                       AND r.organization_id = app.current_org_id()))
        WITH CHECK (EXISTS (SELECT 1 FROM app.roles r WHERE r.id = role_id
                            AND r.organization_id = app.current_org_id()));

    CREATE TABLE app.memberships (
        id uuid PRIMARY KEY,
        organization_id uuid NOT NULL REFERENCES app.organizations(id) ON DELETE CASCADE,
        user_id uuid NOT NULL REFERENCES app.users(id),
        role_id uuid NOT NULL REFERENCES app.roles(id),
        status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended')),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (organization_id, id),
        UNIQUE (organization_id, user_id)
    );
    CREATE INDEX ix_memberships_user ON app.memberships (user_id);

    CREATE TABLE app.invitations (
        id uuid PRIMARY KEY,
        organization_id uuid NOT NULL REFERENCES app.organizations(id) ON DELETE CASCADE,
        email citext NOT NULL,
        role_id uuid NOT NULL REFERENCES app.roles(id),
        client_grants jsonb NOT NULL DEFAULT '[]'::jsonb,
        token_hash bytea NOT NULL UNIQUE,
        expires_at timestamptz NOT NULL,
        accepted_at timestamptz,
        accepted_by uuid REFERENCES app.users(id),
        revoked_at timestamptz,
        invited_by uuid NOT NULL REFERENCES app.users(id),
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (organization_id, id)
    );
    CREATE UNIQUE INDEX uq_invitations_open ON app.invitations (organization_id, email)
        WHERE accepted_at IS NULL AND revoked_at IS NULL;

    -- ------------------------------------------------------------------ clients
    CREATE TABLE app.clients (
        id uuid PRIMARY KEY,
        organization_id uuid NOT NULL REFERENCES app.organizations(id) ON DELETE CASCADE,
        name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
        legal_name text,
        website_url text,
        industry text,
        markets text[] NOT NULL DEFAULT '{{}}',
        languages text[] NOT NULL DEFAULT '{{}}',
        currency char(3) NOT NULL CHECK (currency ~ '^[A-Z]{{3}}$'),
        timezone text NOT NULL DEFAULT 'UTC',
        status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','archived')),
        monthly_spend_cap_micros bigint CHECK (monthly_spend_cap_micros >= 0),
        total_spend_cap_micros bigint CHECK (total_spend_cap_micros >= 0),
        row_version integer NOT NULL DEFAULT 1,
        created_by uuid REFERENCES app.users(id),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        deleted_at timestamptz,
        UNIQUE (organization_id, id)
    );
    CREATE INDEX ix_clients_org_status ON app.clients (organization_id, status) WHERE deleted_at IS NULL;

    CREATE TABLE app.client_memberships (
        id uuid PRIMARY KEY,
        organization_id uuid NOT NULL,
        client_id uuid NOT NULL,
        user_id uuid NOT NULL,
        role_id uuid NOT NULL REFERENCES app.roles(id),
        created_by uuid REFERENCES app.users(id),
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (organization_id, id),
        UNIQUE (organization_id, client_id, user_id),
        FOREIGN KEY (organization_id, client_id) REFERENCES app.clients(organization_id, id) ON DELETE CASCADE,
        -- a client member must be a member of the same organization
        FOREIGN KEY (organization_id, user_id) REFERENCES app.memberships(organization_id, user_id) ON DELETE CASCADE
    );
    CREATE INDEX ix_client_memberships_user ON app.client_memberships (organization_id, user_id);

    -- -------------------------------------------------------------------- audit
    CREATE TABLE app.audit_chain_heads (
        organization_id uuid PRIMARY KEY REFERENCES app.organizations(id) ON DELETE CASCADE,
        last_seq bigint NOT NULL,
        last_hash bytea NOT NULL
    );

    CREATE TABLE app.audit_logs (
        id uuid NOT NULL,
        organization_id uuid NOT NULL REFERENCES app.organizations(id) ON DELETE CASCADE,
        seq bigint NOT NULL,
        occurred_at timestamptz NOT NULL DEFAULT now(),
        actor_type text NOT NULL CHECK (actor_type IN ('user','system','agent','platform_operator')),
        actor_id uuid,
        on_behalf_of uuid,
        action text NOT NULL,
        resource_type text NOT NULL,
        resource_id uuid,
        client_id uuid,
        before jsonb,
        after jsonb,
        request_id text,
        prev_hash bytea NOT NULL,
        hash bytea NOT NULL,
        PRIMARY KEY (organization_id, occurred_at, id)
    ) PARTITION BY RANGE (occurred_at);
    CREATE INDEX ix_audit_logs_org_seq ON app.audit_logs (organization_id, seq);
    CREATE INDEX ix_audit_logs_resource ON app.audit_logs (organization_id, resource_type, resource_id);

    -- Monthly partition helper (used here and by the partition maintenance job).
    CREATE FUNCTION app.ensure_monthly_partitions(p_table text, p_from date, p_months int)
    RETURNS void LANGUAGE plpgsql AS $$
    DECLARE m date; part text;
    BEGIN
        FOR i IN 0..p_months - 1 LOOP
            m := (date_trunc('month', p_from) + make_interval(months => i))::date;
            part := format('%s_%s', p_table, to_char(m, 'YYYYMM'));
            EXECUTE format(
                'CREATE TABLE IF NOT EXISTS app.%I PARTITION OF app.%I FOR VALUES FROM (%L) TO (%L)',
                part, p_table, m, (m + interval '1 month')::date);
        END LOOP;
    END $$;
    SELECT app.ensure_monthly_partitions('audit_logs', date '2026-11-01', 14);
    CREATE TABLE app.audit_logs_default PARTITION OF app.audit_logs DEFAULT;

    -- Per-organization hash chain (MULTI_TENANCY.md §6). The head row lock
    -- serialises inserts per org; hash = sha256(prev_hash || canonical row).
    CREATE FUNCTION app.audit_chain() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE head app.audit_chain_heads%ROWTYPE;
    BEGIN
        INSERT INTO app.audit_chain_heads (organization_id, last_seq, last_hash)
            VALUES (NEW.organization_id, 0, '\x'::bytea)
            ON CONFLICT (organization_id) DO NOTHING;
        SELECT * INTO head FROM app.audit_chain_heads
            WHERE organization_id = NEW.organization_id FOR UPDATE;
        NEW.seq := head.last_seq + 1;
        NEW.prev_hash := head.last_hash;
        NEW.hash := sha256(NEW.prev_hash || convert_to(app.audit_canonical(NEW), 'UTF8'));
        UPDATE app.audit_chain_heads SET last_seq = NEW.seq, last_hash = NEW.hash
            WHERE organization_id = NEW.organization_id;
        RETURN NEW;
    END $$;
    CREATE FUNCTION app.audit_canonical(r app.audit_logs) RETURNS text
        LANGUAGE sql IMMUTABLE AS $$
        SELECT concat_ws('|', r.organization_id, r.seq, to_char(r.occurred_at AT TIME ZONE 'UTC',
                         'YYYY-MM-DD"T"HH24:MI:SS.US'), r.actor_type, r.actor_id, r.on_behalf_of,
                         r.action, r.resource_type, r.resource_id, r.client_id,
                         r.before::text, r.after::text, r.id)
    $$;
    CREATE TRIGGER trg_audit_chain BEFORE INSERT ON app.audit_logs
        FOR EACH ROW EXECUTE FUNCTION app.audit_chain();

    -- ---------------------------------------------------------------- workflows
    CREATE TABLE app.workflow_runs (
        id uuid PRIMARY KEY,
        organization_id uuid NOT NULL REFERENCES app.organizations(id) ON DELETE CASCADE,
        client_id uuid,
        definition_key text NOT NULL,
        definition_version integer NOT NULL,
        subject_type text,
        subject_id uuid,
        status text NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','running','waiting','paused','succeeded','failed','cancelled')),
        input jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        context jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        error jsonb,
        idempotency_key text NOT NULL,
        started_by uuid REFERENCES app.users(id),
        cancel_requested_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz,
        UNIQUE (organization_id, id),
        UNIQUE (organization_id, idempotency_key),
        FOREIGN KEY (organization_id, client_id) REFERENCES app.clients(organization_id, id)
    );
    CREATE INDEX ix_workflow_runs_subject ON app.workflow_runs (organization_id, subject_type, subject_id);

    CREATE TABLE app.workflow_steps (
        id uuid PRIMARY KEY,
        organization_id uuid NOT NULL,
        run_id uuid NOT NULL,
        step_key text NOT NULL,
        attempt integer NOT NULL DEFAULT 1,
        status text NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','running','waiting','succeeded','failed','cancelled')),
        output jsonb,
        error jsonb,
        wait_key text,
        job_id bigint,
        created_at timestamptz NOT NULL DEFAULT now(),
        started_at timestamptz,
        finished_at timestamptz,
        UNIQUE (organization_id, id),
        UNIQUE (run_id, step_key, attempt),
        FOREIGN KEY (organization_id, run_id) REFERENCES app.workflow_runs(organization_id, id) ON DELETE CASCADE
    );
    CREATE INDEX ix_workflow_steps_wait ON app.workflow_steps (organization_id, wait_key) WHERE status = 'waiting';

    CREATE TABLE app.agent_runs (
        id uuid PRIMARY KEY,
        organization_id uuid NOT NULL,
        workflow_run_id uuid,
        step_id uuid,
        agent_key text NOT NULL,
        agent_version integer NOT NULL,
        status text NOT NULL CHECK (status IN ('running','succeeded','failed','cancelled')),
        input jsonb NOT NULL,
        output jsonb,
        validation_errors jsonb,
        model_ids text[] NOT NULL DEFAULT '{{}}',
        tokens_in integer NOT NULL DEFAULT 0,
        tokens_out integer NOT NULL DEFAULT 0,
        cost_micros_usd bigint NOT NULL DEFAULT 0,
        trace_id text,
        started_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz,
        UNIQUE (organization_id, id),
        FOREIGN KEY (organization_id, workflow_run_id) REFERENCES app.workflow_runs(organization_id, id) ON DELETE CASCADE,
        FOREIGN KEY (organization_id, step_id) REFERENCES app.workflow_steps(organization_id, id) ON DELETE CASCADE
    );

    -- Handler-level dedupe for at-least-once event delivery (no tenant data).
    CREATE TABLE app.processed_events (
        handler text NOT NULL,
        event_id uuid NOT NULL,
        processed_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (handler, event_id)
    );
    """
    )

    for table in (
        "memberships",
        "invitations",
        "clients",
        "client_memberships",
        "audit_chain_heads",
        "audit_logs",
        "workflow_runs",
        "workflow_steps",
        "agent_runs",
    ):
        op.execute(tenant_rls(table))
    for table in ("organizations", "users", "memberships", "clients", "workflow_runs"):
        op.execute(updated_at_trigger(table))

    # role_id cannot be a composite FK (system roles have organization_id NULL), so a
    # trigger enforces "system role or a role of the same organization".
    op.execute(
        """
    CREATE FUNCTION app.assert_role_in_org() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM app.roles r WHERE r.id = NEW.role_id
                       AND (r.organization_id IS NULL OR r.organization_id = NEW.organization_id)) THEN
            RAISE EXCEPTION 'role % is not available in organization %', NEW.role_id, NEW.organization_id
                USING ERRCODE = 'foreign_key_violation';
        END IF;
        RETURN NEW;
    END $$;
    """
    )
    for table in ("memberships", "invitations", "client_memberships"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_role_in_org BEFORE INSERT OR UPDATE OF role_id ON app.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION app.assert_role_in_org()"
        )

    # users: visible to themselves and to members of the current organization.
    op.execute(
        """
    ALTER TABLE app.users ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app.users FORCE ROW LEVEL SECURITY;
    CREATE POLICY users_visible ON app.users FOR SELECT USING (
        id = app.current_user_id()
        OR EXISTS (SELECT 1 FROM app.memberships m
                   WHERE m.user_id = users.id AND m.organization_id = app.current_org_id()));
    CREATE POLICY users_self_update ON app.users FOR UPDATE
        USING (id = app.current_user_id()) WITH CHECK (id = app.current_user_id());
    ALTER TABLE app.user_identities ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app.user_identities FORCE ROW LEVEL SECURITY;
    CREATE POLICY identities_self ON app.user_identities FOR SELECT USING (user_id = app.current_user_id());
    """
    )

    # ----------------------------------------------------------------- grants
    op.execute(
        rf"""
    GRANT SELECT, INSERT, UPDATE, DELETE ON
        app.organizations, app.roles, app.role_permissions, app.memberships, app.invitations,
        app.clients, app.client_memberships, app.workflow_runs, app.workflow_steps, app.agent_runs
        TO {APP};
    GRANT SELECT, INSERT, UPDATE ON app.audit_chain_heads TO {APP};
    GRANT SELECT, INSERT ON app.audit_logs TO {APP};          -- append-only
    GRANT SELECT, UPDATE (display_name, locale, timezone) ON app.users TO {APP};
    GRANT SELECT ON app.user_identities TO {APP};
    GRANT SELECT, INSERT, DELETE ON app.processed_events TO {APP};
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO {OPS};
    REVOKE UPDATE, DELETE ON app.audit_logs FROM {OPS};
    """
    )

    # ------------------------------------------- SECURITY DEFINER entry points
    # Owned by the BYPASSRLS ops role; each one is narrowly scoped and re-checks
    # the caller identity from the transaction context.
    op.execute(
        rf"""
    CREATE FUNCTION app.resolve_user(p_new_user_id uuid, p_new_identity_id uuid,
                                     p_issuer text, p_subject text, p_email citext,
                                     p_email_verified boolean, p_display_name text)
    RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = app, pg_temp AS $$
    DECLARE uid uuid;
    BEGIN
        SELECT i.user_id INTO uid FROM app.user_identities i
            WHERE i.issuer = p_issuer AND i.subject = p_subject;
        IF uid IS NULL THEN
            uid := p_new_user_id;           -- UUIDv7 generated by the application
            INSERT INTO app.users (id, email, email_verified, display_name, last_login_at)
                VALUES (uid, p_email, p_email_verified, coalesce(p_display_name, ''), now());
            INSERT INTO app.user_identities (id, user_id, issuer, subject)
                VALUES (p_new_identity_id, uid, p_issuer, p_subject);
        ELSE
            UPDATE app.users SET email = p_email, email_verified = p_email_verified,
                   last_login_at = now()
             WHERE id = uid AND status = 'active';
            IF NOT FOUND THEN RETURN NULL; END IF;   -- deactivated users cannot log in
        END IF;
        RETURN uid;
    END $$;

    CREATE FUNCTION app.orgs_for_user(p_user uuid)
    RETURNS TABLE (id uuid, slug citext, name text, status text, role_key text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
        SELECT o.id, o.slug, o.name, o.status, r.key
          FROM app.memberships m
          JOIN app.organizations o ON o.id = m.organization_id
          JOIN app.roles r ON r.id = m.role_id
         WHERE m.user_id = p_user
           AND p_user = app.current_user_id()      -- callers can only list their own orgs
           AND m.status = 'active' AND o.status NOT IN ('deleted')
         ORDER BY o.name
    $$;

    CREATE FUNCTION app.find_invitation(p_token_hash bytea)
    RETURNS TABLE (id uuid, organization_id uuid, email citext, role_id uuid,
                   expires_at timestamptz, accepted_at timestamptz, revoked_at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
        SELECT id, organization_id, email, role_id, expires_at, accepted_at, revoked_at
          FROM app.invitations WHERE token_hash = p_token_hash
           AND app.current_user_id() IS NOT NULL
    $$;

    ALTER FUNCTION app.resolve_user(uuid, uuid, text, text, citext, boolean, text) OWNER TO {OPS};
    ALTER FUNCTION app.orgs_for_user(uuid) OWNER TO {OPS};
    ALTER FUNCTION app.find_invitation(bytea) OWNER TO {OPS};
    REVOKE ALL ON FUNCTION app.resolve_user(uuid, uuid, text, text, citext, boolean, text),
                           app.orgs_for_user(uuid), app.find_invitation(bytea) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION app.resolve_user(uuid, uuid, text, text, citext, boolean, text),
                              app.orgs_for_user(uuid), app.find_invitation(bytea) TO {APP};
    GRANT EXECUTE ON FUNCTION app.current_org_id(), app.current_user_id() TO {APP}, {OPS};
    """
    )

    # ------------------------------------------------------------ seed roles
    # System roles have organization_id NULL, which no tenant policy admits on write;
    # seed as the BYPASSRLS ops role (the migrator is a member).
    op.execute(f"SET LOCAL ROLE {OPS}")
    for role_id, key, scope, perms in SYSTEM_ROLES:
        name = key.replace("_", " ").title()
        op.execute(
            f"INSERT INTO app.roles (id, organization_id, key, name, scope, is_system) "
            f"VALUES ('{role_id}', NULL, '{key}', '{name}', '{scope}', true)"
        )
        values = ", ".join(f"('{role_id}', '{p}')" for p in perms)
        op.execute(f"INSERT INTO app.role_permissions (role_id, permission) VALUES {values}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("DROP SCHEMA app CASCADE")
