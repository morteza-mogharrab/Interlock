#!/usr/bin/env bash
# Build the three Interlock images for linux/amd64 (what Fargate runs) and push them to
# the ECR repositories the Terraform module created.
#
#   scripts/push-images.sh                 # build from this checkout
#   scripts/push-images.sh --from ghcr.io/OWNER   # re-tag released images instead of building
#
# Needs: docker with buildx, the AWS CLI signed in to the target account, and a
# `terraform apply` of deploy/terraform/aws that has at least created the ECR repositories
# (the README's first apply does exactly that with -target).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TF_DIR="${TF_DIR:-$ROOT/deploy/terraform/aws}"
TAG="${TAG:-1.0.0}"
FROM=""
if [[ "${1:-}" == "--from" ]]; then
  FROM="${2:?--from needs a registry prefix such as ghcr.io/OWNER}"
fi

repos_json="$(terraform -chdir="$TF_DIR" output -json ecr_repositories)"
repo() { python3 -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$repos_json" "$1"; }

interlock="$(repo interlock)"
console="$(repo interlock-console)"
workloads="$(repo interlock-workloads)"
registry="${interlock%%/*}"
region="$(cut -d. -f4 <<<"$registry")"

echo "Signing in to $registry"
aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$registry"

push() { # name target-repo [build args...]
  local name="$1" dest="$2"; shift 2
  if [[ -n "$FROM" ]]; then
    docker pull --platform linux/amd64 "$FROM/$name:$TAG"
    docker tag "$FROM/$name:$TAG" "$dest:$TAG"
    docker push "$dest:$TAG"
  else
    docker buildx build --platform linux/amd64 --provenance=false --push -t "$dest:$TAG" "$@"
  fi
}

push interlock "$interlock" --target runtime "$ROOT"
push interlock-workloads "$workloads" --target workloads "$ROOT"
push interlock-console "$console" "$ROOT/console"

echo "Pushed $TAG to:"
printf '  %s\n' "$interlock" "$console" "$workloads"
