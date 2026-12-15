"""Set an organization's AI data-classification flags (ADR-0020). Platform operators only.

    uv run python scripts/set_ai_processing_flags.py --org <uuid|slug> \\
        --test-fixture true --operator "jane (platform ops)" --reason "eval fixture org for M1"

Connects as the platform-operations role (ADP_DB_OPS_URL or --database-url, user
adpilot_platform_ops). The database enforces the rest (migration 0007): only that role may change
the flags, operator and reason are mandatory, and the change is written to the organization's
hash-chained audit log in the same transaction.

* --test-fixture true: the org holds only synthetic / controlled test data; its agent runs may use
  external providers when ADP_AI_EXTERNAL_PROVIDERS=test-data-only. Never set it on an org that
  holds data of a real agency or client.
* --external-processing-approved true: only after Q-08 is closed and the agency accepted the AI
  processing terms (AI_DATA_HANDLING.md §5).
* --monthly-spend-limit-micros-usd N | default: the org's monthly AI spend limit (M1 step 3);
  `default` falls back to ADP_AI_DEFAULT_MONTHLY_SPEND_LIMIT_MICROS_USD.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from typing import Any

import psycopg

OPS_ROLE = "adpilot_platform_ops"
FLAGS = ("is_test_fixture", "ai_external_processing_approved", "ai_monthly_spend_limit_micros_usd")
UNCHANGED: Any = object()  # sentinel: None means "back to the environment default" for the limit


def _limit(value: str) -> int | None:
    if value == "default":
        return None
    try:
        micros = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected USD micros (integer) or 'default'") from None
    if micros < 0:
        raise argparse.ArgumentTypeError("the limit cannot be negative")
    return micros


def _bool(value: str) -> bool:
    if value.lower() in {"true", "1", "yes"}:
        return True
    if value.lower() in {"false", "0", "no"}:
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--database-url", default=os.environ.get("ADP_DB_OPS_URL"))
    p.add_argument("--org", required=True, help="organization id (uuid) or slug")
    p.add_argument("--test-fixture", type=_bool)
    p.add_argument("--external-processing-approved", type=_bool)
    p.add_argument(
        "--monthly-spend-limit-micros-usd",
        type=_limit,
        default=UNCHANGED,
        help="monthly AI spend limit in USD micros (e.g. 25000000 = 25 USD), or 'default'",
    )
    p.add_argument("--operator", required=True, help="who makes the change (recorded in the audit log)")
    p.add_argument("--reason", required=True, help="why (recorded in the audit log)")
    args = p.parse_args(argv)
    if not args.database_url:
        p.error("set ADP_DB_OPS_URL or pass --database-url (connect as adpilot_platform_ops)")
    if (
        args.test_fixture is None
        and args.external_processing_approved is None
        and args.monthly_spend_limit_micros_usd is UNCHANGED
    ):
        p.error("nothing to change: pass --test-fixture, --external-processing-approved or a spend limit")
    if not args.operator.strip() or not args.reason.strip():
        p.error("--operator and --reason must not be empty")
    return args


def set_flags(
    database_url: str,
    org: str,
    *,
    operator: str,
    reason: str,
    is_test_fixture: bool | None = None,
    ai_external_processing_approved: bool | None = None,
    ai_monthly_spend_limit_micros_usd: int | None = UNCHANGED,
) -> dict[str, Any]:
    """Apply the change in one transaction; returns {"id", "slug", "before", "after"}."""
    changes: dict[str, Any] = {
        k: v
        for k, v in (
            ("is_test_fixture", is_test_fixture),
            ("ai_external_processing_approved", ai_external_processing_approved),
        )
        if v is not None
    }
    if ai_monthly_spend_limit_micros_usd is not UNCHANGED:
        changes["ai_monthly_spend_limit_micros_usd"] = ai_monthly_spend_limit_micros_usd
    try:
        org_id: uuid.UUID | None = uuid.UUID(org)
    except ValueError:
        org_id = None
    with psycopg.connect(database_url) as conn, conn.transaction():
        member = conn.execute("SELECT pg_has_role(current_user, %s, 'MEMBER')", (OPS_ROLE,)).fetchone()
        if not member or not member[0]:
            raise PermissionError(f"connect as {OPS_ROLE}: the current role cannot change AI processing flags")
        conn.execute("SELECT set_config('app.platform_operator', %s, true)", (operator,))
        conn.execute("SELECT set_config('app.change_reason', %s, true)", (reason,))
        where, key = ("id = %s", org_id) if org_id else ("slug = %s", org)
        row = conn.execute(
            f"SELECT id, slug, {', '.join(FLAGS)} FROM app.organizations WHERE {where} FOR UPDATE", (key,)
        ).fetchone()
        if row is None:
            raise LookupError(f"organization {org!r} not found")
        before = dict(zip(FLAGS, row[2:], strict=True))
        assignments = ", ".join(f"{k} = %s" for k in changes)
        conn.execute(f"UPDATE app.organizations SET {assignments} WHERE id = %s", (*changes.values(), row[0]))
        return {"id": str(row[0]), "slug": row[1], "before": before, "after": {**before, **changes}}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = set_flags(
            args.database_url,
            args.org,
            operator=args.operator,
            reason=args.reason,
            is_test_fixture=args.test_fixture,
            ai_external_processing_approved=args.external_processing_approved,
            ai_monthly_spend_limit_micros_usd=args.monthly_spend_limit_micros_usd,
        )
    except (PermissionError, LookupError, psycopg.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{result['slug']} ({result['id']}): {result['before']} -> {result['after']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
