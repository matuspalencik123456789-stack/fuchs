#!/usr/bin/env bash
# GitHub foundation for the first AWS staging deployment (no AWS involved).
#
# Run by the REPOSITORY OWNER with their own `gh` login (admin rights). The Claude Code session
# cannot do this: its GitHub access refuses branch protection, environments and variables.
#
#   scripts/github-staging-foundation.sh show                 # read-only: current state + payloads
#   scripts/github-staging-foundation.sh check <sha>          # read-only: all required checks green?
#   scripts/github-staging-foundation.sh create-main <sha>    # main at a CI-green commit, make it default
#   scripts/github-staging-foundation.sh protect-main         # ruleset: PR + required checks, no force push/deletion
#   scripts/github-staging-foundation.sh staging-env          # environment "staging": reviewer + main only
#   scripts/github-staging-foundation.sh trusted-branch       # repository variable TRUSTED_BRANCH=main
#   scripts/github-staging-foundation.sh verify               # read everything back
#
# Run the steps in this order. None of them touches AWS, creates AWS credentials or sets any
# AWS_* variable: AWS stays unreachable until the AWS role variables exist (infra/terraform/README.md).
set -euo pipefail

REPO="matuspalencik123456789-stack/fuchs"
OWNER_ID=271151704            # user account that owns the repository (environment reviewer)
TRUSTED=main
ACTIONS_APP_ID=15368          # GitHub Actions app: required checks must come from it
# Exact check-run names produced by .github/workflows/ci.yml and terraform.yml (verified from real runs).
REQUIRED_CHECKS=(backend frontend e2e security workflow-lint "images (backend)" "images (web)" "images (keycloak)" static)

api() { gh api -H "Accept: application/vnd.github+json" -H "X-GitHub-Api-Version: 2022-11-28" "$@"; }

ruleset_json() {
  local checks
  checks=$(printf '%s\n' "${REQUIRED_CHECKS[@]}" | jq -R --argjson app "$ACTIONS_APP_ID" '{context: ., integration_id: $app}' | jq -s .)
  jq -n --argjson checks "$checks" --arg ref "refs/heads/$TRUSTED" '{
    name: "trusted-branch-main",
    target: "branch",
    enforcement: "active",
    bypass_actors: [],
    conditions: {ref_name: {include: [$ref], exclude: []}},
    rules: [
      {type: "deletion"},
      {type: "non_fast_forward"},
      {type: "pull_request", parameters: {
        required_approving_review_count: 0,
        dismiss_stale_reviews_on_push: true,
        require_code_owner_review: false,
        require_last_push_approval: false,
        required_review_thread_resolution: true}},
      {type: "required_status_checks", parameters: {
        strict_required_status_checks_policy: true,
        required_status_checks: $checks}}
    ]}'
}

env_json() {
  jq -n --argjson id "$OWNER_ID" '{
    wait_timer: 0,
    prevent_self_review: false,
    reviewers: [{type: "User", id: $id}],
    deployment_branch_policy: {protected_branches: false, custom_branch_policies: true}}'
}

require_green() {
  local sha=$1 missing=0 name concl
  for name in "${REQUIRED_CHECKS[@]}"; do
    concl=$(api "repos/$REPO/commits/$sha/check-runs?per_page=100" \
      --jq "[.check_runs[] | select(.name == \"$name\" and .app.id == $ACTIONS_APP_ID)] | sort_by(.completed_at) | last | .conclusion // \"missing\"")
    printf '  %-20s %s\n' "$name" "$concl"
    [ "$concl" = success ] || missing=1
  done
  [ "$missing" = 0 ] || { echo "Refusing: not every required check succeeded on $sha"; exit 1; }
}

case "${1:-show}" in
  show)
    api "repos/$REPO" --jq '"default branch: \(.default_branch)   owner: \(.owner.login) (\(.owner.type) \(.owner.id))"'
    api "repos/$REPO/branches?per_page=100" --jq '.[] | "branch: \(.name)  protected=\(.protected)"'
    echo "--- ruleset payload (protect-main):"; ruleset_json
    echo "--- environment payload (staging-env) + deployment branch policy {name: \"$TRUSTED\", type: \"branch\"}:"; env_json
    ;;
  check)
    sha=${2:?usage: check <full commit sha>}
    echo "Required checks on $sha:"; require_green "$sha" && echo "all required checks succeeded"
    ;;
  create-main)
    sha=${2:?usage: create-main <full commit sha>}
    [[ $sha =~ ^[0-9a-f]{40}$ ]] || { echo "need a full 40-character commit sha"; exit 1; }
    if api "repos/$REPO/git/ref/heads/$TRUSTED" >/dev/null 2>&1; then echo "branch $TRUSTED already exists — not touching it"; exit 1; fi
    echo "Required checks on $sha:"; require_green "$sha"
    api -X POST "repos/$REPO/git/refs" -f ref="refs/heads/$TRUSTED" -f sha="$sha" --jq '"created \(.ref) at \(.object.sha)"'
    api -X PATCH "repos/$REPO" -f default_branch="$TRUSTED" --jq '"default branch now: \(.default_branch)"'
    ;;
  protect-main)
    api "repos/$REPO/git/ref/heads/$TRUSTED" >/dev/null || { echo "create $TRUSTED first"; exit 1; }
    ruleset_json | api -X POST "repos/$REPO/rulesets" --input - --jq '"ruleset \(.name) id=\(.id) enforcement=\(.enforcement)"'
    ;;
  staging-env)
    env_json | api -X PUT "repos/$REPO/environments/staging" --input - --jq '"environment \(.name) ok"'
    existing=$(api "repos/$REPO/environments/staging/deployment-branch-policies" --jq '[.branch_policies[].name] | join(",")')
    if [[ ",$existing," != *",$TRUSTED,"* ]]; then
      api -X POST "repos/$REPO/environments/staging/deployment-branch-policies" -f name="$TRUSTED" -f type=branch --jq '"deployment branch policy: \(.name)"'
    fi
    ;;
  trusted-branch)
    if api "repos/$REPO/actions/variables/TRUSTED_BRANCH" >/dev/null 2>&1; then
      api -X PATCH "repos/$REPO/actions/variables/TRUSTED_BRANCH" -f name=TRUSTED_BRANCH -f value="$TRUSTED"
    else
      api -X POST "repos/$REPO/actions/variables" -f name=TRUSTED_BRANCH -f value="$TRUSTED"
    fi
    echo "TRUSTED_BRANCH=$TRUSTED (enables oidc-subject-check on $TRUSTED; AWS still needs the role variables)"
    ;;
  verify)
    api "repos/$REPO" --jq '"default branch: \(.default_branch)"'
    api "repos/$REPO/rulesets" --jq '.[] | "ruleset: \(.name) id=\(.id) enforcement=\(.enforcement)"'
    for id in $(api "repos/$REPO/rulesets" --jq '.[].id'); do
      api "repos/$REPO/rulesets/$id" --jq '"  targets: \(.conditions.ref_name.include)  bypass: \(.bypass_actors | length)",
        (.rules[] | "  rule: \(.type) \(if .type == "required_status_checks" then ([.parameters.required_status_checks[].context] | join(", ")) else "" end)")'
    done
    api "repos/$REPO/environments/staging" --jq '"environment staging: reviewers=\([.protection_rules[]? | select(.type=="required_reviewers") | .reviewers[].reviewer.login]) branch_policy=\(.deployment_branch_policy)"' || true
    api "repos/$REPO/environments/staging/deployment-branch-policies" --jq '"  allowed branches: \([.branch_policies[].name])"' || true
    api "repos/$REPO/environments/staging/secrets" --jq '"  environment secrets (must be 0): \(.total_count)"' || true
    api "repos/$REPO/actions/secrets" --jq '"repository secrets: \([.secrets[].name])  (must contain no AWS keys)"' || true
    api "repos/$REPO/actions/variables" --jq '"repository variables: \([.variables[] | "\(.name)=\(.value)"])"' || true
    ;;
  *) sed -n '2,15p' "$0"; exit 2 ;;
esac
