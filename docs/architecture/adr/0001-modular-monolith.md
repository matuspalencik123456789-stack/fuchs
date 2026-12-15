# ADR-0001: Modular monolith with enforced module boundaries

* **Status**: Accepted
* **Date**: 2026-11-30

## Context
ADPILOT has ~20 business capabilities, a small team (3–5 engineers), strong transactional coupling (campaign version + approval + audit + job enqueue must commit atomically) and no proven scaling hotspot yet.

## Decision
Build a single Python codebase (`adpilot`) organised into modules with explicit public facades (`public.py`, `events.py`), deployed as one image in process roles `api` and `worker` (originally also `scheduler`; dropped in M0 because every Procrastinate worker runs the de-duplicated periodic deferrer — spike Q-04). Module boundaries are enforced by `import-linter` contracts in CI; modules own their tables; cross-module communication via facades (sync) or domain events delivered as jobs (async).

## Alternatives considered
* **Microservices**: independent deployability and scaling, but distributed transactions/sagas for every approval/publish path, network failure modes, per-service infra and observability overhead; premature for team size.
* **Unstructured monolith**: fastest initially, but boundaries erode and later extraction becomes infeasible.
* **Serverless functions**: poor fit for long-running agent/sync jobs and connection-pooled Postgres with RLS context.

## Consequences
* + ACID transactions across modules; simple local dev; one deployment pipeline.
* + Extraction path preserved (facades + events) if a module needs independent scaling (likely candidates: provider sync, AI workers).
* − Requires discipline (lint contracts, code review) to keep boundaries.
* − One bad deploy affects all functions → mitigated by staged rollout and fast rollback.
* Revisit when: team > 15 engineers, or a module needs a different runtime/scaling profile not solvable by worker pools.
