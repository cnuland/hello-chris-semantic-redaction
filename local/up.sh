#!/usr/bin/env bash
# up.sh -- the whole stack on Podman. No Kubernetes, no kind, no kube play.
#
# Same containers, same Praxis config file, same scenario catalogue as the
# OpenShift deployment, so what you prove here is what you deploy there.
#
#   local/up.sh           start (fetches models and builds missing images)
#   local/down.sh         stop and remove everything
#
# Ports on your machine (override with env):
#   GATEWAY_PORT=8080   Praxis gateway (OpenAI-compatible) -- what the CLI uses
#   PORTAL_PORT=8088    visual portal
#   POLICY_PORT=8090    policy standalone port (dev only: no gateway cap)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NET=hcsr
P="${PREFIX:-localhost/hcsr-}"; T="${TAG:-local}"
SIM="${SIM_IMAGE:-ghcr.io/llm-d/llm-d-inference-sim:v1.0.2}"
MODELS="${MODELS_DIR:-$ROOT/models}"
GATEWAY_PORT="${GATEWAY_PORT:-8080}"; PORTAL_PORT="${PORTAL_PORT:-8088}"; POLICY_PORT="${POLICY_PORT:-8090}"

log() { printf '\033[1m[up]\033[0m %s\n' "$*"; }

# ---- prerequisites ----------------------------------------------------------
[[ -f "$MODELS/complexity/model.safetensors" && -f "$MODELS/sensitivity/model.safetensors" ]] || "$ROOT/hack/fetch-models.sh" "$MODELS"
need=()
for i in redaction guardrail policy saas-edge portal; do podman image exists "$P$i:$T" || need+=(apps); done
podman image exists "${P}llm-d-sc:$T" || need+=(llm-d-sc)
podman image exists "${P}praxis:$T" || need+=(praxis)
for w in $(printf '%s\n' "${need[@]:-}" | sort -u); do [[ -n "$w" ]] && PREFIX="$P" TAG="$T" "$ROOT/hack/build-images.sh" "$w"; done
podman image exists "$SIM" || podman pull -q "$SIM" >/dev/null

podman network exists "$NET" || podman network create "$NET" >/dev/null
"$ROOT/local/down.sh" --quiet || true

run() {  # run <name> [podman args...] -- <image> [cmd...]
  local name="$1"; shift
  podman run -d --name "hcsr-$name" --network "$NET" --network-alias "hcsr-$name" --restart on-failure "$@" >/dev/null
  log "started $name"
}

# ---- llm-d-sc: one process per signal ---------------------------------------
for c in complexity sensitivity; do
  run "sc-$c" -v "$MODELS/$c:/models:ro,Z" -e LLM_D_SC_CLASSIFIER="$c" "${P}llm-d-sc:$T"
done

# ---- simulated vLLM model servers --------------------------------------------
# Local models answer in `random` mode; the external model runs in `echo` mode
# so it returns the de-identified text it received and every placeholder comes
# back to be restored. Latencies differ so the cost trade-off is visible.
run sim-local-small "$SIM" --port 8000 --model granite-3.3-2b-instruct --mode random \
    --time-to-first-token 60ms --inter-token-latency 8ms --max-model-len 8192
run sim-local-large "$SIM" --port 8000 --model granite-3.3-8b-instruct --mode random \
    --time-to-first-token 180ms --inter-token-latency 20ms --max-model-len 8192
run sim-external "$SIM" --port 8000 --model frontier-sim --mode echo \
    --time-to-first-token 350ms --inter-token-latency 4ms --max-model-len 16384

# ---- the pattern's own services ----------------------------------------------
run redaction "${P}redaction:$T"
run guardrail "${P}guardrail:$T"
run saas-edge -e UPSTREAM_BASE_URL=http://hcsr-sim-external:8000 -e UPSTREAM_MODEL=frontier-sim \
    -e EDGE_LABEL="external SaaS model (simulated vLLM)" "${P}saas-edge:$T"
run policy \
    --network-alias hcsr-policy-local --network-alias hcsr-policy-redact-egress --network-alias hcsr-policy-direct-egress \
    -p "127.0.0.1:$POLICY_PORT:8090" \
    -e LLM_D_SC_COST_ADDR=hcsr-sc-complexity:50051 -e LLM_D_SC_SENSITIVITY_ADDR=hcsr-sc-sensitivity:50051 \
    -e REDACTION_URL=http://hcsr-redaction:8080 -e GUARDRAIL_URL=http://hcsr-guardrail:8080 -e EXTERNAL_URL=http://hcsr-saas-edge:8080 \
    -e LOCAL_SMALL_URL=http://hcsr-sim-local-small:8000 -e LOCAL_SMALL_MODEL=granite-3.3-2b-instruct \
    -e LOCAL_LARGE_URL=http://hcsr-sim-local-large:8000 -e LOCAL_LARGE_MODEL=granite-3.3-8b-instruct \
    "${P}policy:$T"

# ---- gateway + portal ---------------------------------------------------------
run praxis -p "127.0.0.1:$GATEWAY_PORT:8080" \
    -v "$ROOT/deploy/base/praxis/config.yaml:/etc/praxis/config.yaml:ro,Z" "${P}praxis:$T"
run portal -p "127.0.0.1:$PORTAL_PORT:8080" -e GATEWAY_URL=http://hcsr-praxis:8080 "${P}portal:$T"

# ---- wait for readiness --------------------------------------------------------
log "waiting for the stack (classifiers load and warm up first)..."
for i in $(seq 1 90); do
  if curl -fsS "http://127.0.0.1:$PORTAL_PORT/healthz" >/dev/null 2>&1 \
     && curl -fsS "http://127.0.0.1:$POLICY_PORT/healthz" >/dev/null 2>&1 \
     && podman logs hcsr-sc-sensitivity 2>&1 | grep -q READY \
     && podman logs hcsr-sc-complexity 2>&1 | grep -q READY; then
    log "ready."
    cat <<MSG

  Portal   http://localhost:$PORTAL_PORT
  Gateway  http://localhost:$GATEWAY_PORT/v1/chat/completions   (Praxis + llm_d_sc)
  CLI      demo/hcsr run S3        (or: demo/hcsr run --all)

MSG
    exit 0
  fi
  sleep 2
done
log "stack did not become ready in time; container states:"
podman ps -a --filter name=hcsr- --format '{{.Names}}\t{{.Status}}'
exit 1
