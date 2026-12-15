#!/usr/bin/env bash
# Supply-chain gate (pins are refreshed by Dependabot, .github/dependabot.yml): every GitHub Action is pinned to a full commit SHA and every container
# image used by a workflow or Dockerfile is pinned to a digest. Run in CI (workflow-lint job).
set -euo pipefail
cd "$(dirname "$0")/.."
fail=0

bad=$(grep -nE '^[[:space:]]*-?[[:space:]]*uses:' .github/workflows/*.yml | grep -vE '@[0-9a-f]{40}([[:space:]]|$)' || true)
if [ -n "$bad" ]; then echo "Actions not pinned to a commit SHA:"; echo "$bad"; fail=1; fi

# image references: `image:` keys and registry/repo:tag tokens passed to docker run
bad=$(grep -nE '(^[[:space:]]*image:|docker run)' .github/workflows/*.yml \
  | grep -oE '[a-z0-9.-]+\.io/[a-z0-9./_-]+:[A-Za-z0-9._-]+(@sha256:[0-9a-f]{64})?|image:[[:space:]]*[^[:space:]]+' \
  | grep -vE '@sha256:[0-9a-f]{64}' || true)
if [ -n "$bad" ]; then echo "Workflow images without digest:"; echo "$bad"; fail=1; fi

bad=$(grep -nE '^FROM ' infra/docker/*.Dockerfile | grep -vE '@sha256:[0-9a-f]{64}' | grep -vE '^[^:]+:[0-9]+:FROM [a-z-]+( AS [a-z-]+)?$' || true)
if [ -n "$bad" ]; then echo "Dockerfile base images without digest:"; echo "$bad"; fail=1; fi

bad=$(grep -nE '^COPY --from=[a-z0-9.-]+\.[a-z]+/' infra/docker/*.Dockerfile | grep -vE '@sha256:[0-9a-f]{64}' || true)
if [ -n "$bad" ]; then echo "Dockerfile COPY --from images without digest:"; echo "$bad"; fail=1; fi

exit $fail
