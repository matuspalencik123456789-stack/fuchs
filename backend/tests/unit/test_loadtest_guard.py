"""The destructive load test must refuse remote/staging/RDS targets by default."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
_spec = importlib.util.spec_from_file_location("loadtest_guard", SCRIPTS / "loadtest_guard.py")
assert _spec and _spec.loader
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

STAGING_RDS = "postgresql://adpilot:x@adpilot-staging.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com:5432/postgres"
REMOTE = [
    STAGING_RDS,
    "postgresql://u:p@adpilot-staging.cluster-c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com/postgres",
    "postgresql://u:p@adpilot-production.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com/postgres",
    "postgresql://u:p@mydb.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com/postgres",
    "postgresql://u:p@adpilot-loadtest-1.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com/postgres",
    "postgresql://u:p@10.40.20.5:5432/postgres",
    "postgresql://u:p@db.internal/postgres",
    "postgresql://u:p@localhost.attacker.example/postgres",
]


@pytest.mark.parametrize("url", REMOTE)
def test_remote_targets_are_refused_by_default(url: str) -> None:
    with pytest.raises(guard.UnsafeTarget):
        guard.check_target(url, None)


@pytest.mark.parametrize(
    "url",
    [
        STAGING_RDS,
        "postgresql://u:p@adpilot-production.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com/postgres",
        "postgresql://u:p@pg-stage-01.example.net/postgres",
        "postgresql://u:p@mydb.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com/postgres",
    ],
)
def test_staging_production_and_non_throwaway_rds_refused_even_with_confirmation(url: str) -> None:
    with pytest.raises(guard.UnsafeTarget):
        guard.check_target(url, guard.target_host(url))


def test_confirmation_must_name_the_exact_host() -> None:
    url = "postgresql://u:p@adpilot-loadtest-1.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com/postgres"
    with pytest.raises(guard.UnsafeTarget):
        guard.check_target(url, "adpilot-loadtest-2.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com")
    assert guard.check_target(url, "ADPILOT-LOADTEST-1.c1a2b3c4d5e6.eu-central-1.rds.amazonaws.com").startswith(
        "adpilot-loadtest-1."
    )


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost:5432/postgres",
        "postgresql://u:p@127.0.0.1/postgres",
        "postgresql://u:p@[::1]:5432/postgres",
    ],
)
def test_local_targets_need_no_confirmation(url: str) -> None:
    assert guard.check_target(url, None) in guard.LOCAL_HOSTS


def test_cli_refuses_staging_rds_before_touching_the_database() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "loadtest_queue.py"), "--runs", "1"],
        env={"ADP_TEST_ADMIN_URL": STAGING_RDS, "PATH": "/usr/bin:/bin", "PYTHONPATH": str(SCRIPTS.parent / "src")},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 2
    assert "staging/production" in result.stderr
