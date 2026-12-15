# ADR-0021: Product name "Kampely"; `adpilot` stays the internal code name

* Status: accepted (2026-12-15)

## Context
"ADPILOT" is already used by an existing company in the Czech Republic (an adjacent market). The
product needs a distinct public name before staging gets a public domain. The code base uses
`adpilot` in ~740 places (Python package `adpilot`, env prefix `ADP_`, Keycloak realm id, ECR
repositories, IAM paths `/adpilot/`, the already-deployed bootstrap: state bucket
`adpilot-tfstate-<account>`, CI roles, KMS alias, OIDC trust).

## Decision
* Public name: **Kampely**. Domain candidates checked 2026-12-15 via public RDAP: `kampely.com`,
  `.click`, `.link`, `.cz` were unregistered (`.sk`/`.eu` could not be checked that way).
  Trademark search (EUIPO, ÚPV SR/ČR) is the owner's responsibility before launch.
* Everything a person or a third party sees says Kampely: page title, UI text, Keycloak login
  (realm display name, client name), OpenAPI title, the outbound fetcher User-Agent
  (`Kampely-Fetcher/1.0`, seen by client websites), problem-type URIs.
* `adpilot` remains the **internal code name** (identifiers, infrastructure, realm id in the
  issuer URL). Renaming the deployed bootstrap would mean re-creating IAM/OIDC/state for no user
  benefit.

## Consequences
* + No customer-facing collision; no infrastructure churn.
* − Two names in the code base; the realm id `adpilot` is visible in the login URL path
  (`/realms/adpilot/`). Revisit with a full rename when the production AWS account is created
  (a fresh account anyway).
* Historical documents keep "ADPILOT" where they describe past decisions.
