"""Target guard for scripts/loadtest_queue.py (pure, no side effects — unit-tested).

The load test is DESTRUCTIVE for the server it targets: it drops/creates database
`adpilot_load` and runs infra/db/bootstrap.sql with fixed passwords, which RESETS the passwords
of the cluster-wide roles adpilot_app, adpilot_migrator and adpilot_platform_ops — every other
database on that server (e.g. a staging database) loses its credentials.

Rules:
* local hosts (localhost, 127.0.0.1, ::1) run without confirmation;
* any other host needs `--i-understand-this-resets-role-passwords-on <exact host>`;
* hosts that look like staging/production are refused even with confirmation;
* Amazon RDS endpoints are accepted only for throw-away instances named `adpilot-loadtest-*`.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
CONFIRM_FLAG = "--i-understand-this-resets-role-passwords-on"
_SENSITIVE = re.compile(r"(stag|prod)", re.IGNORECASE)
_THROWAWAY_RDS = re.compile(r"^adpilot-loadtest-[a-z0-9-]+\.[a-z0-9]+\.[a-z0-9-]+\.rds\.amazonaws\.com$")


class UnsafeTarget(Exception):
    pass


def target_host(admin_url: str) -> str:
    host = urlsplit(admin_url).hostname
    if not host:
        raise UnsafeTarget("ADP_TEST_ADMIN_URL has no host")
    return host.lower()


def check_target(admin_url: str, confirmed_host: str | None) -> str:
    """Return the host if the load test may run against it, else raise UnsafeTarget."""
    host = target_host(admin_url)
    if host in LOCAL_HOSTS:
        return host
    if _SENSITIVE.search(host):
        raise UnsafeTarget(f"refusing {host!r}: looks like a staging/production server (never allowed)")
    if host.endswith(".rds.amazonaws.com") and not _THROWAWAY_RDS.match(host):
        raise UnsafeTarget(f"refusing {host!r}: RDS targets must be throw-away instances named adpilot-loadtest-*")
    if confirmed_host is None or confirmed_host.lower() != host:
        raise UnsafeTarget(
            f"refusing non-local server {host!r}: this RESETS the cluster-wide ADPILOT role passwords and "
            f"drops database adpilot_load. Re-run with {CONFIRM_FLAG} {host} only for a disposable server."
        )
    return host
