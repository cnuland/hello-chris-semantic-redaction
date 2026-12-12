#!/usr/bin/env bash
# e2e.sh -- validate a running stack end to end. Works against Podman or OpenShift.
#
#   hack/e2e.sh                                       # Podman (local/up.sh)
#   TARGET=kubernetes NAMESPACE=hcsr hack/e2e.sh      # any cluster, via port-forward
#   TARGET=openshift  NAMESPACE=hcsr hack/e2e.sh      # via the Routes
#
# Checks:
#   1. every scenario behaves as specified (demo/hcsr run --all --check)
#   2. the portal serves its page and runs a request through the gateway
#   3. FAIL-CLOSED: with the sensitivity classifier down, a REGULATED prompt
#      stays inside the cluster (then the classifier is restored)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${TARGET:-podman}"
PY="${PYTHON:-python3}"
pass=0; fail=0
ok()  { echo "  PASS  $*"; pass=$((pass+1)); }
bad() { echo "  FAIL  $*"; fail=$((fail+1)); }

NS="${NAMESPACE:-hcsr}"
case "$TARGET" in
  openshift)   # reads the Routes from deploy/overlays/openshift
    GATEWAY="https://$(oc get route hcsr-gateway -n "$NS" -o jsonpath='{.spec.host}')"
    PORTAL="https://$(oc get route hcsr-portal -n "$NS" -o jsonpath='{.spec.host}')" ;;
  kubernetes)  # any cluster: port-forward the two Services
    kubectl port-forward -n "$NS" svc/hcsr-praxis 18080:8080 >/dev/null 2>&1 & PF1=$!
    kubectl port-forward -n "$NS" svc/hcsr-portal 18088:8080 >/dev/null 2>&1 & PF2=$!
    trap 'kill $PF1 $PF2 2>/dev/null || true' EXIT
    for _ in $(seq 1 30); do curl -fsS -o /dev/null http://127.0.0.1:18088/healthz 2>/dev/null && break; sleep 1; done
    GATEWAY=http://127.0.0.1:18080; PORTAL=http://127.0.0.1:18088 ;;
  podman)
    GATEWAY="${GATEWAY:-http://localhost:${GATEWAY_PORT:-8080}}"
    PORTAL="${PORTAL:-http://localhost:${PORTAL_PORT:-8088}}" ;;
  *) echo "TARGET must be podman, kubernetes or openshift" >&2; exit 2 ;;
esac
if [[ "$TARGET" == podman ]]; then
  # Pause, not stop: a stopped container drops out of aardvark-dns, and lookups of its
  # name are then forwarded upstream and can stall the gateway's resolver (seen in CI as
  # EAI_AGAIN for hcsr-policy-local). Paused, the name still resolves and connections
  # hang until the filter times out (as on Kubernetes, where the Service name outlives its pods).
  down() { podman pause hcsr-sc-sensitivity >/dev/null; }
  up()   { podman unpause hcsr-sc-sensitivity >/dev/null; }
else
  # Outage injection. Under Argo CD self-heal, a scaled-down Deployment comes
  # straight back (and NetworkPolicies are allow-lists, so a "deny" can't
  # override the policy that admits Praxis). So when the stack is Argo-managed,
  # auto-sync is paused for the test: set ARGOCD_APP (and ARGOCD_NS, where the
  # Application lives). Without them, the test is skipped, not faked.
  ARGO_TRACKED=$(kubectl get -n "$NS" deploy/hcsr-sc-sensitivity -o jsonpath='{.metadata.annotations.argocd\.argoproj\.io/tracking-id}{.metadata.labels.app\.kubernetes\.io/instance}' 2>/dev/null || true)
  APP="applications.argoproj.io/${ARGOCD_APP:-}"; APPNS="${ARGOCD_NS:-$NS}"
  down() {
    if [[ -n "${ARGOCD_APP:-}" ]]; then
      kubectl patch -n "$APPNS" "$APP" --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}' >/dev/null
    fi
    kubectl scale -n "$NS" deploy/hcsr-sc-sensitivity --replicas=0 >/dev/null
    # Wait until NO classifier pod exists: a Terminating pod still serves its
    # established connections through the grace period.
    for _ in $(seq 1 60); do
      [[ -z "$(kubectl get pods -n "$NS" -l app.kubernetes.io/name=hcsr-sc-sensitivity -o name 2>/dev/null)" ]] && return 0; sleep 2
    done
  }
  up() {
    kubectl scale -n "$NS" deploy/hcsr-sc-sensitivity --replicas=1 >/dev/null
    if [[ -n "${ARGOCD_APP:-}" ]]; then
      kubectl patch -n "$APPNS" "$APP" --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}' >/dev/null
    fi
    kubectl rollout status -n "$NS" deploy/hcsr-sc-sensitivity --timeout=300s >/dev/null
  }
fi
echo "gateway $GATEWAY"; echo "portal  $PORTAL"

echo; echo "[1] scenarios through the gateway"
if HCSR_GATEWAY="$GATEWAY" "$PY" "$ROOT/demo/hcsr" run --all --check; then ok "all scenarios"; else bad "scenario expectations"; fi

echo; echo "[2] portal"
if curl -fsS "$PORTAL/" | grep -q "Semantic Redaction"; then ok "portal page"; else bad "portal page"; fi
n=$(curl -fsS "$PORTAL/api/scenarios" | "$PY" -c 'import json,sys; print(len(json.load(sys.stdin)))' 2>/dev/null || echo 0)
[[ "$n" -ge 7 ]] && ok "portal scenarios ($n)" || bad "portal scenarios ($n)"
d=$(curl -fsS "$PORTAL/api/run" -H 'content-type: application/json' \
      -d '{"prompt":"What is a normal resting heart rate for a healthy adult?"}' \
    | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["decision"]["destination"])' 2>/dev/null || echo error)
[[ "$d" == local-small ]] && ok "portal → gateway round trip ($d)" || bad "portal → gateway round trip ($d)"

echo; echo "[3] fail-closed with the sensitivity classifier down"
if [[ "$TARGET" != podman && -n "${ARGO_TRACKED:-}" && -z "${ARGOCD_APP:-}" ]]; then
  echo "  SKIP  managed by Argo CD; self-heal would restore the classifier mid-test."
  echo "        Rerun with ARGOCD_APP=<application> ARGOCD_NS=<its namespace> to pause auto-sync for the test."
  echo; echo "$pass passed, $fail failed, 1 skipped"; [[ $fail -eq 0 ]]; exit
fi
down
PROMPT=$("$PY" -c 'import json;print(json.dumps({"model":"auto","messages":[{"role":"user","content":[s for s in json.load(open("'"$ROOT"'/demo/scenarios.json")) if s["id"]=="S3"][0]["prompt"]}]}))')
out=$(curl -sS -m 60 "$GATEWAY/v1/chat/completions" -H 'content-type: application/json' -d "$PROMPT" \
      | "$PY" -c 'import json,sys; r=json.load(sys.stdin)["exchange"]; print(r["boundary"]["crossed"], r["decision"]["destination"])' 2>/dev/null || echo "error")
up
[[ "$out" == "False local-"* ]] && ok "classifier down → stayed local ($out)" || bad "classifier down → $out"

echo; echo "$pass passed, $fail failed"
[[ $fail -eq 0 ]]
