"""Readiness (/readyz): can this process serve traffic against this database?

| status                 | HTTP | meaning                                                         |
|------------------------|------|-----------------------------------------------------------------|
| ready                  | 200  | DB reachable, schema present, DB revision == code's Alembic head |
| ready (schema "ahead") | 200  | DB revision unknown to this code = a newer release migrated it;  |
|                        |      | allowed because migrations are expand/contract (backward        |
|                        |      | compatible), so old tasks keep serving during a rollout         |
| migrations_pending     | 503  | DB revision is older than the code's head (or not readable)     |
| schema_missing         | 503  | no Alembic version table / no application schema                |
| database_unavailable   | 503  | connection or query failed                                      |

The response never contains error text, hosts or revision ids.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from adpilot.core.db import Database

_BACKEND_DIR = Path(__file__).resolve().parents[3]  # backend/ (repo) or /app (image)


@dataclass(frozen=True, slots=True)
class CodeRevisions:
    head: str
    known: frozenset[str]


@lru_cache
def code_revisions(alembic_dir: Path = _BACKEND_DIR) -> CodeRevisions:
    config = Config(str(alembic_dir / "alembic.ini"))
    config.set_main_option("script_location", str(alembic_dir / "alembic"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"expected exactly one Alembic head, found {len(heads)}")
    return CodeRevisions(head=heads[0], known=frozenset(r.revision for r in script.walk_revisions()))


@dataclass(frozen=True, slots=True)
class Readiness:
    status: str
    http_status: int
    schema: str | None = None  # "current" | "ahead" | "behind"

    def body(self) -> dict[str, str]:
        return {"status": self.status} | ({"schema": self.schema} if self.schema else {})


async def check_readiness(database: Database, revisions: CodeRevisions | None = None) -> Readiness:
    try:
        revisions = revisions or code_revisions()
    except Exception:  # noqa: BLE001 - a broken image must report not-ready, not crash
        return Readiness("code_revisions_unavailable", 503)
    try:
        async with database.transaction() as session:
            await session.execute(text("SELECT 1"))
            present = (
                await session.execute(
                    text(
                        "SELECT to_regclass('public.alembic_version') IS NOT NULL"
                        " AND to_regclass('app.organizations') IS NOT NULL"
                    )
                )
            ).scalar_one()
            if not present:
                return Readiness("schema_missing", 503)
            try:
                async with session.begin_nested():
                    version = (await session.execute(text("SELECT version_num FROM public.alembic_version"))).scalar()
            except ProgrammingError:
                # Runtime role cannot read the version table yet (granted by migration 0005).
                return Readiness("migrations_pending", 503, "behind")
    except (OSError, DBAPIError):
        return Readiness("database_unavailable", 503)
    except Exception:  # noqa: BLE001 - readiness must never raise
        return Readiness("database_unavailable", 503)

    if version is None:
        return Readiness("schema_missing", 503)
    if version == revisions.head:
        return Readiness("ready", 200, "current")
    if version in revisions.known:
        return Readiness("migrations_pending", 503, "behind")
    return Readiness("ready", 200, "ahead")
