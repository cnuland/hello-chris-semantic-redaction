#!/usr/bin/env bash
# build-modelcar.sh -- stage the two classifier models into a ModelCar build context.
#
#   hack/build-modelcar.sh              # stage + podman build localhost/hcsr-modelcar:local
#   STAGE_ONLY=1 hack/build-modelcar.sh # print the staged dir (for oc start-build --from-dir)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS="${MODELS_DIR:-$ROOT/models}"
OUT="$ROOT/artifacts/modelcar-ctx"
[[ -f "$MODELS/sensitivity/model.safetensors" ]] || "$ROOT/hack/fetch-models.sh" "$MODELS" >&2
rm -rf "$OUT"; mkdir -p "$OUT"
cp -R "$MODELS/complexity" "$MODELS/sensitivity" "$OUT/"
cp "$ROOT/deploy/modelcar/Containerfile" "$OUT/Containerfile"
if [[ "${STAGE_ONLY:-0}" == 1 ]]; then echo "$OUT"; exit 0; fi
podman build -t "${IMAGE:-localhost/hcsr-modelcar:local}" "$OUT"
