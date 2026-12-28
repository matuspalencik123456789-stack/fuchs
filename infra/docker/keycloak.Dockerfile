# syntax=docker/dockerfile:1.7
# Keycloak for staging (ADR-0004 addendum: Keycloak retained for M1).
# Build-time optimized for PostgreSQL; realm imported from a template whose
# secrets/URLs come from environment variables at start (no users, no secrets baked in).
FROM quay.io/keycloak/keycloak:26.8.4-2@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165 AS builder
ENV KC_DB=postgres KC_HEALTH_ENABLED=true KC_METRICS_ENABLED=true
RUN /opt/keycloak/bin/kc.sh build

FROM quay.io/keycloak/keycloak:26.8.4-2@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165
COPY --from=builder /opt/keycloak/ /opt/keycloak/
COPY adpilot-realm.template.json /opt/keycloak/data/import/adpilot-realm.json
ENTRYPOINT ["/opt/keycloak/bin/kc.sh"]
CMD ["start", "--optimized", "--import-realm"]
