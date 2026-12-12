#!/usr/bin/env bash
# fetch-models.sh -- download the two llm-d-sc classifier models at pinned revisions.
#
# Revisions are commit digests (hack/models.lock), so a moved or rewritten
# upstream fails loudly here instead of quietly serving different weights.
# Plain curl against the Hugging Face resolve API: no Python, no hf CLI.
#
# Usage: hack/fetch-models.sh [dest]        (default: ./models)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${1:-$ROOT/models}"
FILES=(model.safetensors tokenizer.json config.json modules.json 1_Pooling/config.json)

grep -v '^#' "$ROOT/hack/models.lock" | while read -r name repo rev; do
  [[ -z "$name" ]] && continue
  out="$DEST/$name"
  if [[ -f "$out/model.safetensors" && -f "$out/.revision" && "$(cat "$out/.revision")" == "$rev" ]]; then
    echo "[models] $name @ ${rev:0:8} already present"; continue
  fi
  echo "[models] $name <- $repo @ ${rev:0:8}"
  mkdir -p "$out/1_Pooling"
  for f in "${FILES[@]}"; do
    curl -fsSL --retry 3 -o "$out/$f" "https://huggingface.co/$repo/resolve/$rev/$f"
  done
  echo "$rev" > "$out/.revision"
done
echo "[models] ready in $DEST"
