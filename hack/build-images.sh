#!/usr/bin/env bash
# build-images.sh -- build every image the demo needs, locally, with podman.
#
#   hack/build-images.sh            # all images
#   hack/build-images.sh apps       # only the five Python services
#   hack/build-images.sh llm-d-sc   # only llm-d-sc
#   hack/build-images.sh praxis     # only Praxis + llm_d_sc filter
#
# Tags are localhost/hcsr-<name>:local unless PREFIX/TAG are set, e.g.
#   PREFIX=quay.io/me/hcsr- TAG=v1 hack/build-images.sh apps
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${PREFIX:-localhost/hcsr-}"
TAG="${TAG:-local}"
WHAT="${1:-all}"

# llm-d-sc is built from upstream at the SHA the Praxis reference integration
# pins. Point LLM_D_SC_SRC at an existing checkout to skip the clone.
LLM_D_SC_GIT="${LLM_D_SC_GIT:-https://github.com/llm-d-incubation/llm-d-semantic-classifier.git}"
LLM_D_SC_REF="${LLM_D_SC_REF:-e660fff96a5c4a4f1c98e02e2220c4f29689fe25}"

apps() {
  for svc in redaction guardrail policy saas-edge portal; do
    echo "[build] ${PREFIX}${svc}:${TAG}"
    podman build -q -t "${PREFIX}${svc}:${TAG}" -f "$ROOT/services/$svc/Containerfile" "$ROOT" >/dev/null
  done
}

llm_d_sc() {
  local src="${LLM_D_SC_SRC:-$ROOT/artifacts/llm-d-sc-src}"
  if [[ -z "${LLM_D_SC_SRC:-}" ]]; then
    if [[ ! -d "$src/.git" ]]; then git clone -q "$LLM_D_SC_GIT" "$src"; fi
    git -C "$src" fetch -q origin "$LLM_D_SC_REF" 2>/dev/null || true
    git -C "$src" checkout -q "$LLM_D_SC_REF"
  fi
  echo "[build] ${PREFIX}llm-d-sc:${TAG} from $src @ $(git -C "$src" rev-parse --short HEAD)"
  podman build -t "${PREFIX}llm-d-sc:${TAG}" -f "$src/Containerfile" "$src"
}

praxis() { IMAGE="${PREFIX}praxis:${TAG}" "$ROOT/hack/build-praxis.sh"; }

case "$WHAT" in
  apps) apps ;;
  llm-d-sc) llm_d_sc ;;
  praxis) praxis ;;
  all) apps; llm_d_sc; praxis ;;
  *) echo "usage: $0 [all|apps|llm-d-sc|praxis]" >&2; exit 2 ;;
esac
