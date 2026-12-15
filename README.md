# Kampely

> Product name **Kampely** (renamed 2026-12-15 — "ADPILOT" is used by an existing company in the Czech
> Republic). `adpilot` remains the internal code name: Python package, AWS resources, IAM paths,
> Keycloak realm id, env prefix `ADP_` (ADR-0021).

Multi-tenant, AI-assisted advertising operations platform for agencies (Google Ads, Meta Ads, TikTok Ads).

* **Architecture**: [`docs/architecture/`](docs/architecture/README.md) (Phase 1 specification, ADRs, spikes)
* **Status**: Phase 2, milestone **M0 CODE COMPLETE — AWS STAGING DEPLOYMENT IN PROGRESS** (see [roadmap](docs/architecture/IMPLEMENTATION_ROADMAP.md#2a-m0-status-updated-2026-11-30-m0-finalization))

## Repository layout

```
backend/    FastAPI modular monolith (Python 3.13, SQLAlchemy 2, Alembic, Procrastinate, Google ADK)
frontend/   Next.js 16 app + Backend-for-Frontend (OIDC, server-side sessions, /api proxy)
infra/      bootstrap SQL, Docker Compose (local), Dockerfiles, Terraform (AWS staging — not applied)
scripts/    repository checks (action/image pin policy, IAM Access Analyzer validation)
docs/       architecture, ADRs, spike reports
```

## Local development

Requirements: Docker, [uv](https://docs.astral.sh/uv/), Node 22 + pnpm 10.

```bash
make dev        # postgres, redis, minio, keycloak, mailpit, grafana-lgtm + migrations
make api        # terminal 1 — http://localhost:8000/docs
make worker     # terminal 2
make web        # terminal 3 — http://localhost:3000  (alice / alice-dev-password, bob / bob-dev-password)
```

Everything in `infra/compose/` (passwords, client secret, session key) is a local-development value.

## Quality gates

```bash
make lint       # ruff, mypy --strict, import-linter contracts, eslint, tsc
make test       # pytest (unit + integration against Postgres) and vitest
make e2e        # browser smoke test against the running stack (see below)
```

`make e2e` checks the production Content Security Policy, which the dev server cannot serve (`next dev`
needs `'unsafe-eval'` and a WebSocket for hot reload). Run it against a production build: stop `make web`,
start `make web-prod` (builds, then serves on :3000), keep `make api` and `make worker` running, then
`make e2e`. CI does the same.

The backend integration suite creates its own database (`adpilot_test`) using `ADP_TEST_ADMIN_URL`
(default `postgresql://postgres:postgres@localhost:5432/postgres`) and includes the blocking tenant-isolation
checks: RLS/FK schema lint, SQL-level isolation as the runtime role, and a cross-tenant sweep over every
org-scoped endpoint in the OpenAPI document.
