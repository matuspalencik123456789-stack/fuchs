#!/usr/bin/env bash
# Render every CI IAM document (modules/ci_iam_policies) for a given account and validate it
# with IAM Access Analyzer. The AWS part needs credentials of an administrator and is a MANUAL
# pre-bootstrap step (see infra/terraform/README.md); it is not run in CI.
#
#   scripts/validate-iam-policies.sh render  <account_id> <state_bucket> <route53_zone_id|-> <trusted_branch>
#     (use "-" for the zone while no staging domain exists: the CI roles then get no Route 53 access)
#   scripts/validate-iam-policies.sh validate                     # uses the rendered files
#
# Rendering is offline: a provider-free `terraform plan` of a throw-away root module (no apply,
# no state, no AWS calls). Validation calls `aws accessanalyzer validate-policy` (read-only).
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
out="${POLICY_OUT_DIR:-$here/.iam-policies}"

render() {
  local account="$1" bucket="$2" zone="$3" branch="$4"
  [ "$zone" = "-" ] && zone=""
  local work; work="$(mktemp -d)"
  mkdir -p "$out"
  cat > "$work/main.tf" <<HCL
module "subjects" {
  source         = "$here/infra/terraform/modules/github_oidc_subjects"
  owner          = "matuspalencik123456789-stack"
  owner_id       = "271151704"
  repository     = "fuchs"
  repository_id  = "1477607508"
  trusted_branch = "$branch"
  environment    = "staging"
}
module "p" {
  source                  = "$here/infra/terraform/modules/ci_iam_policies"
  account_id              = "$account"
  region                  = "eu-central-1"
  oidc_provider_arn       = "arn:aws:iam::$account:oidc-provider/token.actions.githubusercontent.com"
  branch_subject          = module.subjects.branch_subject
  environment_subject     = module.subjects.environment_subject
  state_bucket_name       = "$bucket"
  staging_state_key       = "staging/terraform.tfstate"
  # The real key ARN is only known after bootstrap; Access Analyzer validates syntax/grammar.
  state_kms_key_arn       = "arn:aws:kms:eu-central-1:$account:key/00000000-0000-0000-0000-000000000000"
  staging_route53_zone_id = "$zone"
}
output "docs" { value = module.p }
HCL
  terraform -chdir="$work" init -input=false -backend=false >/dev/null
  terraform -chdir="$work" plan -input=false -out=plan.bin >/dev/null
  terraform -chdir="$work" show -json plan.bin \
    | python3 -c '
import json, sys, pathlib
out = pathlib.Path(sys.argv[1])
docs = json.load(sys.stdin)["planned_values"]["outputs"]["docs"]["value"]
for name, doc in docs.items():
    # only policy documents (JSON strings); skip ARNs, size maps and the merged assertion-only view
    if not isinstance(doc, str) or not doc.startswith("{") or name == "apply":
        continue
    (out / f"{name}.json").write_text(json.dumps(json.loads(doc), indent=2) + "\n")
    print("rendered", out / f"{name}.json")
' "$out"
  rm -rf "$work"
}

validate() {
  local rc=0 f type extra findings
  for f in "$out"/*.json; do
    extra=()
    case "$(basename "$f" .json)" in
      trust_plan|trust_apply) type=RESOURCE_POLICY; extra=(--validate-policy-resource-type AWS::IAM::AssumeRolePolicyDocument) ;;
      state_bucket)           type=RESOURCE_POLICY; extra=(--validate-policy-resource-type AWS::S3::Bucket) ;;
      *)                      type=IDENTITY_POLICY ;;
    esac
    findings="$(aws accessanalyzer validate-policy --region eu-central-1 --policy-type "$type" "${extra[@]}" \
      --policy-document "file://$f" --query 'findings[].[findingType,issueCode,findingDetails]' --output text)"
    if [ -n "$findings" ]; then echo "== $(basename "$f")"; echo "$findings"; fi
    if echo "$findings" | grep -qE '^(ERROR|SECURITY_WARNING)'; then rc=1; fi
  done
  [ "$rc" = 0 ] && echo "Access Analyzer: no ERROR or SECURITY_WARNING findings" || echo "Access Analyzer: blocking findings above"
  return "$rc"
}

case "${1:-}" in
  render) shift; render "$@" ;;
  validate) validate ;;
  *) sed -n '2,10p' "$0"; exit 2 ;;
esac
