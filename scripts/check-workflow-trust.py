#!/usr/bin/env python3
"""OIDC trust gate for .github/workflows (run in CI: workflow-lint job).

Rules (infra/terraform/README.md, "CI trust model"):
1. No workflow grants `id-token: write` at workflow level.
2. Every job with `id-token: write` has an `if:` that requires `vars.TRUSTED_BRANCH != ''` AND
   `github.ref == format('refs/heads/{0}', vars.TRUSTED_BRANCH)` — so AWS stays unreachable while
   TRUSTED_BRANCH is unset, and from any other branch.
3. If the workflow can be triggered by `pull_request`/`pull_request_target`, such a job must
   additionally require `github.event_name == 'push'` (no pull request ever gets a token).
4. `pull_request_target` is not used at all.
5. AWS role assumption (`configure-aws-credentials`) only appears in jobs that satisfy rule 2.

    uv run --no-project --with pyyaml==6.0.4 python scripts/check-workflow-trust.py [workflow.yml ...]
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import yaml

BRANCH_SET = "vars.TRUSTED_BRANCH != ''"
REF_IS_TRUSTED = "github.ref == format('refs/heads/{0}', vars.TRUSTED_BRANCH)"
PUSH_ONLY = "github.event_name == 'push'"


def _triggers(doc: dict[Any, Any]) -> set[str]:
    on = doc.get("on", doc.get(True))  # YAML 1.1 parses a bare `on` key as True
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return set(on)
    return set(on or {})


def _grants_id_token(perms: Any) -> bool:
    return perms == "write-all" or (isinstance(perms, dict) and perms.get("id-token") == "write")


def check(path: Path) -> list[str]:
    doc = yaml.safe_load(path.read_text())
    errors: list[str] = []
    triggers = _triggers(doc)
    if "pull_request_target" in triggers:
        errors.append(f"{path.name}: pull_request_target is not allowed")
    if _grants_id_token(doc.get("permissions")):
        errors.append(f"{path.name}: id-token: write at workflow level (grant it per trusted job only)")
    for name, job in (doc.get("jobs") or {}).items():
        condition = " ".join(str(job.get("if", "")).split())
        uses_aws = any("configure-aws-credentials" in str(step.get("uses", "")) for step in job.get("steps") or [])
        if not (_grants_id_token(job.get("permissions")) or uses_aws):
            continue
        if uses_aws and not _grants_id_token(job.get("permissions")) and not _grants_id_token(doc.get("permissions")):
            errors.append(f"{path.name}:{name}: uses AWS credentials without a job-level id-token grant")
        for needed in (BRANCH_SET, REF_IS_TRUSTED):
            if needed not in condition:
                errors.append(f"{path.name}:{name}: id-token job must have `if:` containing {needed!r}")
        if triggers & {"pull_request", "pull_request_target"} and PUSH_ONLY not in condition:
            errors.append(f"{path.name}:{name}: PR-triggerable workflow; id-token job must require {PUSH_ONLY!r}")
    return errors


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[1]
    files = [Path(a) for a in argv] or sorted((root / ".github" / "workflows").glob("*.yml"))
    errors = [e for f in files for e in check(f)]
    for e in errors:
        print(f"::error::{e}")
    print(f"checked {len(files)} workflows: {'OK' if not errors else f'{len(errors)} violation(s)'}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
