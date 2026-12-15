"""Shared fixtures. Integration tests need a PostgreSQL superuser URL in
ADP_TEST_ADMIN_URL (default: local docker `postgres:postgres@localhost:5432`).
A fresh database `adpilot_test` is created per test session and migrated with Alembic."""

from __future__ import annotations

import os

TEST_DB = os.environ.setdefault("ADP_TEST_DB_NAME", "adpilot_test")
PG_HOST = os.environ.setdefault("ADP_TEST_PG_HOST", "localhost")
PG_PORT = os.environ.setdefault("ADP_TEST_PG_PORT", "5432")
os.environ.setdefault("ADP_TEST_ADMIN_URL", f"postgresql://postgres:postgres@{PG_HOST}:{PG_PORT}/postgres")

# Settings must point at the test database before adpilot modules read them.
os.environ["ADP_ENV"] = "ci"
os.environ["ADP_DB_URL"] = f"postgresql+psycopg://adpilot_app:app@{PG_HOST}:{PG_PORT}/{TEST_DB}"
os.environ["ADP_DB_MIGRATOR_URL"] = f"postgresql+psycopg://adpilot_migrator:migrator@{PG_HOST}:{PG_PORT}/{TEST_DB}"
os.environ["ADP_OIDC_ISSUER"] = "https://idp.test/realms/adpilot"
os.environ["ADP_OIDC_AUDIENCE"] = "adpilot-api"
# Redis DB 15 so a developer's local Redis (DB 0) is never flushed by the tests.
os.environ["ADP_REDIS_URL"] = os.environ.get("ADP_TEST_REDIS_URL", f"redis://{PG_HOST}:6379/15")
os.environ["ADP_LOG_JSON"] = "false"
os.environ["ADP_LOG_LEVEL"] = "WARNING"
