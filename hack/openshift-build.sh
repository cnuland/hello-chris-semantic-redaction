#!/usr/bin/env bash
# openshift-build.sh -- build every image inside the cluster (no local podman,
# no registry credentials, works from an arm64 laptop for amd64 nodes).
#
#   oc project <your-namespace>
#   oc apply -f deploy/base/images.yaml -f deploy/base/builds.yaml
#   hack/openshift-build.sh            # all images
#   hack/openshift-build.sh apps       # only the five Python services
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WHAT="${1:-all}"
FOLLOW="${FOLLOW:---wait}"

apps() {
  # Stage a clean copy: --from-dir uploads everything, and .venv/models must not ride along.
  local ctx="$ROOT/artifacts/app-ctx"
  rm -rf "$ctx"; mkdir -p "$ctx"
  rsync -a --exclude-from="$ROOT/.containerignore" --exclude='.git' "$ROOT/services" "$ROOT/demo" "$ctx/"
  for svc in redaction guardrail policy saas-edge portal; do
    echo "[oc] hcsr-$svc"; oc start-build "hcsr-$svc" --from-dir="$ctx" $FOLLOW >/dev/null &
  done
  wait
}
llm_d_sc() { echo "[oc] hcsr-llm-d-sc (from upstream git)"; oc start-build hcsr-llm-d-sc $FOLLOW >/dev/null; }
praxis()   { echo "[oc] hcsr-praxis"; oc start-build hcsr-praxis --from-dir="$(STAGE_ONLY=1 "$ROOT/hack/build-praxis.sh")" $FOLLOW >/dev/null; }
modelcar() { echo "[oc] hcsr-modelcar"; oc start-build hcsr-modelcar --from-dir="$(STAGE_ONLY=1 "$ROOT/hack/build-modelcar.sh")" $FOLLOW >/dev/null; }

case "$WHAT" in
  apps) apps ;; llm-d-sc) llm_d_sc ;; praxis) praxis ;; modelcar) modelcar ;;
  all) apps; modelcar; llm_d_sc & praxis & wait ;;
  *) echo "usage: $0 [all|apps|llm-d-sc|praxis|modelcar]" >&2; exit 2 ;;
esac
echo "[oc] done: $(oc get is -o name | grep -c hcsr-) image streams"
