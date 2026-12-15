#!/usr/bin/env python3
"""Attack/acceptance scenarios against the rendered CI IAM documents.

    scripts/validate-iam-policies.sh render 123456789012 adpilot-tfstate-123456789012 Z0000000000000000000 main
    python3 scripts/check-iam-scenarios.py .iam-policies

This is a deliberately small re-implementation of IAM's identity-policy evaluation (explicit
Deny > Allow > implicit deny; Action/Resource wildcards; StringEquals, StringNotEquals,
StringLike, ArnEquals/ArnLike, Bool). It is regression evidence for OUR documents, not a proof of
AWS behaviour: the authoritative checks are IAM Access Analyzer and the IAM policy simulator
(`aws iam simulate-custom-policy`), which need AWS credentials (infra/terraform/README.md).
Standard library only, so it runs in CI without extra dependencies.
"""

from __future__ import annotations

import fnmatch
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ACCOUNT = "123456789012"
IAM = f"arn:aws:iam::{ACCOUNT}"
BOUNDARY = f"{IAM}:policy/adpilot/adpilot-staging-boundary"
STATE_BUCKET = f"arn:aws:s3:::adpilot-tfstate-{ACCOUNT}"
STATE_OBJECT = f"{STATE_BUCKET}/staging/terraform.tfstate"
STATE_LOCK = f"{STATE_OBJECT}.tflock"


def _like(pattern: str, value: str) -> bool:
    # IAM wildcards: * any sequence (incl. empty, across '/'), ? one character; case-sensitive.
    return re.fullmatch(fnmatch.translate(pattern), value) is not None


def _action_match(pattern: str, action: str) -> bool:
    return fnmatch.fnmatchcase(action.lower(), pattern.lower())


def _as_list(v: object) -> list[str]:
    return [v] if isinstance(v, str) else list(v)  # type: ignore[arg-type]


def _conditions_hold(cond: dict[str, dict[str, object]], ctx: dict[str, str]) -> bool:
    for op, pairs in cond.items():
        for key, expected in pairs.items():
            values = _as_list(expected)
            actual = ctx.get(key)
            if op == "StringEquals":
                ok = actual is not None and actual in values
            elif op == "StringNotEquals":
                ok = actual is None or actual not in values  # absent key => true for negated operators
            elif op in ("StringLike", "ArnLike"):
                ok = actual is not None and any(_like(p, actual) for p in values)
            elif op == "ArnEquals":
                ok = actual is not None and actual in values
            elif op == "Bool":
                ok = actual is not None and actual.lower() in [str(x).lower() for x in values]
            else:
                raise ValueError(f"unsupported condition operator {op} — extend the evaluator")
            if not ok:
                return False
    return True


def evaluate(statements: list[dict], action: str, resource: str, ctx: dict[str, str]) -> str:
    allowed = False
    for s in statements:
        if not any(_action_match(a, action) for a in _as_list(s["Action"])):
            continue
        if not any(_like(r, resource) for r in _as_list(s["Resource"])):
            continue
        if not _conditions_hold(s.get("Condition", {}), ctx):
            continue
        if s["Effect"] == "Deny":
            return "DENY (explicit)"
        allowed = True
    return "ALLOW" if allowed else "DENY (implicit)"


@dataclass
class Case:
    who: str
    action: str
    resource: str
    expect: str  # "ALLOW" or "DENY"
    ctx: dict[str, str] = field(default_factory=dict)
    why: str = ""


def cases() -> list[Case]:
    staging = f"{IAM}:role/adpilot/staging"
    return [
        # ---- point 2: exact S3 operations of `terraform init` + `terraform plan` (inventory recorded
        # with Terraform 1.13.5 against an S3 emulator): plan role must allow exactly these.
        Case("plan", "s3:ListBucket", STATE_BUCKET, "ALLOW", {"s3:prefix": "env:/"}, "ListObjectsV2 prefix=env:/"),
        Case("plan", "s3:GetObject", STATE_OBJECT, "ALLOW", why="HeadObject/GetObject state"),
        Case("plan", "s3:PutObject", STATE_LOCK, "ALLOW", why="acquire lock"),
        Case("plan", "s3:GetObject", STATE_LOCK, "ALLOW", why="read back lock"),
        Case("plan", "s3:DeleteObject", STATE_LOCK, "ALLOW", why="release lock"),
        Case("plan", "s3:PutObject", STATE_OBJECT, "DENY", why="plan never writes state"),
        Case("plan", "s3:DeleteObject", STATE_OBJECT, "DENY"),
        Case("plan", "s3:GetObject", f"{STATE_BUCKET}/bootstrap/terraform.tfstate", "DENY", why="other state"),
        Case("plan", "s3:ListBucket", STATE_BUCKET, "DENY", {"s3:prefix": "bootstrap/"}),
        Case(
            "plan",
            "kms:Decrypt",
            "arn:aws:kms:eu-central-1:123456789012:key/00000000-0000-0000-0000-000000000000",
            "ALLOW",
            {"kms:ViaService": "s3.eu-central-1.amazonaws.com", "kms:EncryptionContext:aws:s3:arn": STATE_OBJECT},
            "SSE-KMS without Bucket Key",
        ),
        Case(
            "plan",
            "kms:Decrypt",
            "arn:aws:kms:eu-central-1:123456789012:key/00000000-0000-0000-0000-000000000000",
            "DENY",
            {"kms:ViaService": "s3.eu-central-1.amazonaws.com", "kms:EncryptionContext:aws:s3:arn": STATE_BUCKET},
            "with a Bucket Key the context is the bucket ARN -> denied (why bootstrap disables it)",
        ),
        # ---- staging-stack refresh needs (AWS provider v6.74 source, see infra/terraform/README.md)
        Case(
            "plan",
            "s3:ListBucket",
            "arn:aws:s3:::adpilot-staging-assets-123456789012",
            "ALLOW",
            why="aws_s3_bucket refresh = HeadBucket",
        ),
        Case(
            "plan",
            "s3:GetObject",
            "arn:aws:s3:::adpilot-staging-assets-123456789012/org/x",
            "DENY",
            why="no object reads",
        ),
        Case(
            "plan",
            "secretsmanager:ListSecretVersionIds",
            "arn:aws:secretsmanager:eu-central-1:123456789012:secret:adpilot-staging/db-app-AbCdEf",
            "ALLOW",
            {"aws:RequestedRegion": "eu-central-1"},
            why="write-only secret versions refresh via ListSecretVersionIds",
        ),
        Case(
            "plan",
            "secretsmanager:GetSecretValue",
            "arn:aws:secretsmanager:eu-central-1:123456789012:secret:adpilot-staging/db-app-AbCdEf",
            "DENY",
            {"aws:RequestedRegion": "eu-central-1"},
            "plan role never reads secret values",
        ),
        Case(
            "plan",
            "iam:GetOpenIDConnectProvider",
            f"{IAM}:oidc-provider/token.actions.githubusercontent.com",
            "ALLOW",
            why="OIDC data source looked up by ARN",
        ),
        Case(
            "apply", "iam:GetOpenIDConnectProvider", f"{IAM}:oidc-provider/token.actions.githubusercontent.com", "ALLOW"
        ),
        # ---- bootstrap state (bootstrap/terraform.tfstate) is unreadable for both CI roles
        *[
            Case(role, "s3:GetObject", f"{STATE_BUCKET}/bootstrap/terraform.tfstate", "DENY", why="bootstrap state")
            for role in ("plan", "apply")
        ],
        *[
            Case(
                role,
                "kms:Decrypt",
                "arn:aws:kms:eu-central-1:123456789012:key/00000000-0000-0000-0000-000000000000",
                "DENY",
                {
                    "kms:ViaService": "s3.eu-central-1.amazonaws.com",
                    "kms:EncryptionContext:aws:s3:arn": f"{STATE_BUCKET}/bootstrap/terraform.tfstate",
                },
                "state key only for staging/ objects",
            )
            for role in ("plan", "apply")
        ],
        Case("apply", "s3:PutObject", STATE_OBJECT, "ALLOW"),
        Case("apply", "s3:DeleteObject", STATE_OBJECT, "DENY"),
        # ---- point 4: boundary integrity
        Case("apply", "iam:DeleteRolePermissionsBoundary", f"{staging}/adpilot-staging-api-task", "DENY"),
        Case(
            "apply",
            "iam:PutRolePermissionsBoundary",
            f"{staging}/adpilot-staging-api-task",
            "DENY",
            {"iam:PermissionsBoundary": f"{IAM}:policy/adpilot/other"},
            "swap to another boundary",
        ),
        Case(
            "apply",
            "iam:PutRolePermissionsBoundary",
            f"{staging}/adpilot-staging-api-task",
            "DENY",
            {"iam:PermissionsBoundary": "arn:aws:iam::aws:policy/AdministratorAccess"},
        ),
        *[
            Case("apply", a, BOUNDARY, "DENY", why="modify/version/delete/replace the boundary policy")
            for a in (
                "iam:CreatePolicyVersion",
                "iam:DeletePolicyVersion",
                "iam:SetDefaultPolicyVersion",
                "iam:DeletePolicy",
                "iam:CreatePolicy",
                "iam:TagPolicy",
                "iam:UntagPolicy",
            )
        ],
        Case(
            "apply",
            "iam:CreateRole",
            f"{staging}/adpilot-staging-new",
            "ALLOW",
            {"iam:PermissionsBoundary": BOUNDARY},
            "exact boundary + /adpilot/staging/ path",
        ),
        Case("apply", "iam:CreateRole", f"{staging}/adpilot-staging-new", "DENY", why="no boundary"),
        Case(
            "apply",
            "iam:CreateRole",
            f"{staging}/adpilot-staging-new",
            "DENY",
            {"iam:PermissionsBoundary": f"{BOUNDARY}-v2"},
            "near-miss boundary ARN",
        ),
        Case(
            "apply",
            "iam:CreateRole",
            f"{IAM}:role/adpilot/prod/x",
            "DENY",
            {"iam:PermissionsBoundary": BOUNDARY},
            "wrong path",
        ),
        Case("apply", "iam:CreateRole", f"{IAM}:role/x", "DENY", {"iam:PermissionsBoundary": BOUNDARY}, "root path"),
        Case(
            "apply",
            "iam:PutRolePolicy",
            f"{IAM}:role/adpilot/adpilot-gha-terraform-apply-staging",
            "DENY",
            {"iam:PermissionsBoundary": BOUNDARY},
            "self-modification",
        ),
        Case("apply", "iam:UpdateAssumeRolePolicy", f"{IAM}:role/adpilot/adpilot-gha-terraform-plan", "DENY"),
        Case(
            "apply",
            "iam:AttachRolePolicy",
            f"{staging}/adpilot-staging-api-task",
            "DENY",
            {"iam:PermissionsBoundary": BOUNDARY, "iam:PolicyARN": "arn:aws:iam::aws:policy/AdministratorAccess"},
        ),
        Case(
            "apply",
            "iam:UpdateOpenIDConnectProviderThumbprint",
            f"{IAM}:oidc-provider/token.actions.githubusercontent.com",
            "DENY",
        ),
        Case("apply", "s3:PutBucketPolicy", STATE_BUCKET, "DENY"),
        # RDS log export group: managed by Terraform (retention + KMS), only the staging instance's
        Case("apply", "logs:CreateLogGroup", f"arn:aws:logs:eu-central-1:{ACCOUNT}:log-group:/aws/rds/instance/adpilot-staging/postgresql", "ALLOW"),
        Case("apply", "logs:CreateLogGroup", f"arn:aws:logs:eu-central-1:{ACCOUNT}:log-group:/aws/rds/instance/other-db/postgresql", "DENY", why="no other RDS instance's group"),
        Case("apply", "logs:CreateLogGroup", f"arn:aws:logs:eu-central-1:{ACCOUNT}:log-group:/aws/lambda/x", "DENY", why="no foreign log groups"),
        Case(
            "apply",
            "kms:ScheduleKeyDeletion",
            "arn:aws:kms:eu-central-1:123456789012:key/00000000-0000-0000-0000-000000000000",
            "DENY",
        ),
        # ---- point 4: PassRole only to the intended services, only the intended roles
        Case(
            "apply",
            "iam:PassRole",
            f"{staging}/adpilot-staging-api-task",
            "ALLOW",
            {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
        ),
        Case(
            "apply",
            "iam:PassRole",
            f"{staging}/adpilot-staging-api-exec",
            "ALLOW",
            {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
        ),
        Case(
            "apply",
            "iam:PassRole",
            f"{staging}/adpilot-staging-vpc-flow-logs",
            "ALLOW",
            {"iam:PassedToService": "vpc-flow-logs.amazonaws.com"},
        ),
        Case(
            "apply",
            "iam:PassRole",
            f"{staging}/adpilot-staging-api-task",
            "DENY",
            {"iam:PassedToService": "ec2.amazonaws.com"},
            "wrong service",
        ),
        Case(
            "apply",
            "iam:PassRole",
            f"{staging}/adpilot-staging-vpc-flow-logs",
            "DENY",
            {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
            "flow-logs role to ECS",
        ),
        Case(
            "apply",
            "iam:PassRole",
            f"{staging}/adpilot-staging-gha-deploy",
            "DENY",
            {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
            "deploy role is never passable",
        ),
        Case(
            "apply",
            "iam:PassRole",
            f"{IAM}:role/adpilot/adpilot-gha-terraform-apply-staging",
            "DENY",
            {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
        ),
        # ---- roles created by the stack (boundary caps them)
        Case("boundary", "iam:CreateRole", f"{staging}/x", "DENY", {"iam:PermissionsBoundary": BOUNDARY}),
        Case(
            "boundary",
            "iam:PassRole",
            f"{staging}/adpilot-staging-migrate-task",
            "ALLOW",
            {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
        ),
        Case(
            "boundary",
            "iam:PassRole",
            f"{staging}/adpilot-staging-gha-deploy",
            "DENY",
            {"iam:PassedToService": "ecs-tasks.amazonaws.com"},
        ),
        Case("boundary", "s3:GetObject", STATE_OBJECT, "DENY", why="stack roles never read Terraform state"),
    ]


def main(rendered: Path) -> int:
    docs = {p.stem: json.loads(p.read_text()) for p in rendered.glob("*.json")}
    principals = {
        "plan": docs["plan_read"]["Statement"] + docs["state_plan"]["Statement"],
        "apply": docs["apply_resources"]["Statement"]
        + docs["apply_iam_and_guardrails"]["Statement"]
        + docs["state_apply"]["Statement"],
        "boundary": docs["staging_boundary"]["Statement"],
    }
    failures = 0
    for c in cases():
        got = evaluate(principals[c.who], c.action, c.resource, c.ctx)
        ok = got.startswith(c.expect)
        failures += not ok
        print(
            f"{'ok ' if ok else 'FAIL'} {c.who:8} {c.action:42} {c.resource.split(':')[-1][:58]:58} -> {got}"
            + (f"   [{c.why}]" if c.why else "")
        )
    # Coupling guard for the KMS condition above (Bucket Key changes the encryption context).
    bootstrap = (Path(__file__).resolve().parents[1] / "infra/terraform/bootstrap/main.tf").read_text()
    deploy = (Path(__file__).resolve().parents[1] / "infra/terraform/envs/staging/github_deploy.tf").read_text()
    if re.search(r'data "aws_iam_openid_connect_provider"[^}]*\burl\s*=', deploy):
        print("FAIL the OIDC provider data source must use arn, not url (url needs iam:ListOpenIDConnectProviders)")
        failures += 1
    if "bucket_key_enabled = false" not in bootstrap:
        print("FAIL bootstrap state bucket must have bucket_key_enabled = false (encryption-context condition)")
        failures += 1
    total = len(cases())
    print(f"\n{total - min(failures, total)} ok, {failures} failed (local evaluator — not AWS; see module docstring)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else ".iam-policies")))
