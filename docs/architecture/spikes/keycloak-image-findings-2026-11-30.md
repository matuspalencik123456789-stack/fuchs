# Keycloak image — vulnerability findings (Q-22)

* **Date**: 2026-11-30 · **Scanner**: Trivy 0.67.2 (vulnerability DB of 2026-11-19 as reported in the
  scan metadata) · **Command**: `trivy image --severity HIGH,CRITICAL --format json quay.io/keycloak/keycloak:26.8.2`
* **Image**: `quay.io/keycloak/keycloak:26.8.2@sha256:7e66a96e4739239070aeaf72e4c5decf0f7f682cfc725b9f7ea2b336eaba38b3`
  (the digest our `infra/docker/keycloak.Dockerfile` is now pinned to)

## Findings

| Severity | Package | Installed | Fixed in | ID | Location / note |
|---|---|---|---|---|---|
| HIGH | `com.google.guava:guava` (Java) | 33.6.0-jre | **33.7.2** | CVE-2026-102554 | `opt/keycloak/lib/lib/main/com.google.guava.guava-33.6.0-jre.jar` — Denial of Service via unthrottled memory allocation |
| HIGH | `java-21-openjdk-headless` (RHEL/UBI 9.9) | 1:21.0.13.1.2-1.2.el9 | no fix | CVE-2026-91403 | OpenJDK: distrust of eMudhra intermediate CA certificates |
| HIGH | `sqlite-libs` (UBI 9.9) | 3.34.1-11.el9_8 | no fix | CVE-2026-119373 | heap overflow in FTS5 (DoS) |
| HIGH | `sqlite-libs` | 3.34.1-11.el9_8 | no fix | CVE-2026-119379 | crafted session changesets |
| HIGH | `sqlite-libs` | 3.34.1-11.el9_8 | no fix | CVE-2026-119586 | `.recover` command |

No CRITICAL findings.

## Verification of the bundled JAR (2026-11-30)
* Image `quay.io/keycloak/keycloak:26.8.2@sha256:7e66a96e4739239070aeaf72e4c5decf0f7f682cfc725b9f7ea2b336eaba38b3`
  contains `/opt/keycloak/lib/lib/main/com.google.guava.guava-33.6.0-jre.jar`
  (sha256 `dc573e1f…7713b3`); its `META-INF/maven/.../pom.properties` says `version=33.6.0-jre`,
  `MANIFEST.MF` says `Bundle-Version: 33.6.0.jre`. Our image (`infra/docker/keycloak.Dockerfile`)
  ships the same JAR.
* Affected: Guava ≤ 33.7.1, fixed in 33.7.2 (CVE-2026-102554, per the Trivy DB of 2026-11-30).

## Is a patched upstream image available? — No (checked 2026-11-30)
* Newest Keycloak release tag on github.com/keycloak/keycloak: **26.8.2** (no 26.8.3 / 26.9.x).
* quay.io has no `26.8.3`, `26.8.4`, `26.9.0` or `26.9.1` tag.
* Even `quay.io/keycloak/keycloak:nightly` (`999.0.0-SNAPSHOT`, digest `sha256:3e4d90f9…`) still
  ships `guava-33.6.0-jre.jar` — the fix has not landed upstream yet.

## How CI treats them (after the M0-finalization review)
`images` job, three Trivy steps per image:
1. **CRITICAL gate, fixed or unfixed** (`--severity CRITICAL --exit-code 1`, *no* `--ignore-unfixed`)
   — blocking for all three images.
2. **Fixable-HIGH gate** (`--ignore-unfixed --severity HIGH --exit-code 1`) — blocking for our own
   images (backend, web); not for Keycloak (third-party, Q-22).
3. **Report: all HIGH including unfixed** (`--exit-code 0`) — so the four unfixed OS findings are
   visible in every run instead of being filtered out.

## Assessment
* **Guava** [Guessing about reachability]: we have not established whether any Keycloak code path
  that processes attacker-controlled input reaches the affected Guava API. Worst case is a DoS of the
  IdP, not a confidentiality breach. Staging exposure is limited by WAF rate limiting and the blocked
  admin console; there is no production deployment.
* **sqlite-libs** [Likely]: shipped in the UBI base for `rpm`/system tooling; Keycloak itself uses
  PostgreSQL, not SQLite. Not reachable from Keycloak's network surface.
* **OpenJDK CA distrust**: a trust-store policy update, not a code-execution issue; Keycloak's outbound
  TLS in our setup is limited to the database (RDS CA) and, later, identity brokering.

## Options (none taken yet — decision for the CTO, Q-22)
| Option | Effort | Risk | Notes |
|---|---|---|---|
| A. Wait for an upstream Keycloak release with Guava ≥ 33.7.2 | none | exposure until then, **no date known** (not even in nightly) | Dependabot proposes the bump; E2E + Trivy verify it |
| B. Rebuild our Keycloak image with Guava 33.7.2 replacing the bundled JAR, then `kc.sh build` | small code, real test effort | binary compatibility of a minor Guava bump inside Quarkus; must pass full login/logout/E2E, admin console and realm import; must be redone per Keycloak upgrade | **not done**: requires compatibility tests first; not to be applied ad hoc |
| C. Vendor-supported build (e.g. Red Hat build of Keycloak) | subscription | different release cadence | availability of a patched build **not verified** |
| D. Reduce exposure while on A | small | residual DoS risk | WAF rate limiting (exists), admin console blocked (exists), staging only — no production |

Recommendation: A + D for staging now (no production exists); decide B or C before any production
launch if upstream has not shipped a fix by then. "Waiting" is therefore one option among four, not
the only one.
