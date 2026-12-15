# Developer entry points. Infrastructure runs in Docker; app processes run on the host.
COMPOSE := docker compose -f infra/compose/docker-compose.yml

.PHONY: infra migrate api worker web web-prod dev test lint e2e openapi down

infra:            ## start postgres, redis, minio, keycloak, mailpit, grafana-lgtm
	$(COMPOSE) up -d

migrate:          ## apply database migrations (owner role)
	cd backend && uv sync && uv run alembic upgrade head

api:              ## FastAPI with reload on :8000
	cd backend && set -a && . ../infra/compose/app.env && set +a && uv run uvicorn --factory adpilot.main_api:app --reload --port 8000

worker:           ## Procrastinate worker (all queues)
	cd backend && set -a && . ../infra/compose/app.env && set +a && uv run python -m adpilot.main_worker

web:              ## Next.js dev server on :3000
	cd frontend && pnpm install && set -a && . ../infra/compose/app.env && set +a && pnpm dev

web-prod:         ## production build + server on :3000 (same CSP as deployed; what `make e2e` expects)
	cd frontend && pnpm install && pnpm build && set -a && . ../infra/compose/app.env && set +a && NODE_ENV=production pnpm start

dev: infra migrate ## infra + migrations; then run `make api`, `make worker`, `make web` in three terminals
	@echo "Now run: make api | make worker | make web   (login: alice / alice-dev-password)"

test:             ## backend + frontend tests (needs `make infra` for Postgres)
	cd backend && uv run pytest -q
	cd frontend && pnpm test

lint:
	cd backend && uv run ruff format --check src tests alembic scripts && uv run ruff check src tests alembic scripts && uv run mypy && uv run lint-imports
	cd frontend && pnpm lint && pnpm typecheck

openapi:          ## regenerate the API contract and frontend types
	cd backend && uv run python scripts/export_openapi.py
	cd frontend && pnpm gen:api

e2e:              ## browser smoke test; needs `make api`, `make worker` and `make web-prod` (not `make web`)
	cd frontend && pnpm e2e:smoke

down:
	$(COMPOSE) down
