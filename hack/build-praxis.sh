#!/usr/bin/env bash
# build-praxis.sh -- build Praxis with the llm_d_sc filter compiled in.
#
# Uses the filter repo's own staging script, then applies ONE fix to the staged
# copy (never to your praxis checkout): a workspace [patch] that unifies the
# filter's `git` dependency on praxis-proxy-{core,filter} with the workspace's
# local crates. Without it cargo builds two copies of praxis_filter and fails
# with E0308 "multiple different versions of crate praxis_filter". The filter's
# Cargo.toml documents exactly this remedy.
#
# Usage:
#   hack/build-praxis.sh                      # -> localhost/praxis-llm-d-sc:local
#   IMAGE=quay.io/me/praxis-llm-d-sc:v1 hack/build-praxis.sh
#   STAGE_ONLY=1 hack/build-praxis.sh         # print the context dir, don't build
#                                             # (used for OpenShift binary builds)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FILTER_REPO="${FILTER_REPO:-$HOME/llm-d-sc-praxis-filter}"
export PRAXIS_ROOT="${PRAXIS_ROOT:-$HOME/praxis}"
IMAGE="${IMAGE:-localhost/praxis-llm-d-sc:local}"
CTX="${CTX:-$ROOT/artifacts/praxis-ctx}"

[[ -x "$FILTER_REPO/hack/stage-build-context.sh" ]] || {
  echo "FATAL: filter repo not found at $FILTER_REPO (git clone https://github.com/cnuland/llm-d-sc-praxis-filter)" >&2; exit 1; }

"$FILTER_REPO/hack/stage-build-context.sh" "$CTX" >/dev/null

MANIFEST="$CTX/praxis/Cargo.toml"
if ! grep -q '^\[patch."https://github.com/praxis-proxy/praxis"\]' "$MANIFEST"; then
  cat >> "$MANIFEST" <<'TOML'

# Added by hello-chris-semantic-redaction/hack/build-praxis.sh (staged copy only).
[patch."https://github.com/praxis-proxy/praxis"]
praxis-proxy-core = { path = "core" }
praxis-proxy-filter = { path = "filter" }
TOML
fi

# Toolchain pinning. Praxis pins rust 1.96.0 (+ clippy, rust-analyzer) in
# rust-toolchain.toml, while Containerfile.praxis builds FROM rust:1.96-alpine,
# a tag that floats (it is 1.96.1 today). The mismatch makes every build
# download a whole toolchain inside the image build, and a transient network
# failure there kills a 10-minute build. Pin the builder image to the exact
# channel, and drop the editor-only components the build never uses.
TOOLCHAIN="$(sed -n 's/^channel *= *"\(.*\)"/\1/p' "$CTX/praxis/rust-toolchain.toml")"
if [[ -n "$TOOLCHAIN" ]]; then
  sed -i.bak "s#^FROM rust:[0-9.]*-alpine#FROM docker.io/library/rust:${TOOLCHAIN}-alpine#" "$CTX/Containerfile.praxis"
  sed -i.bak '/^components *=/d' "$CTX/praxis/rust-toolchain.toml"
  rm -f "$CTX/Containerfile.praxis.bak" "$CTX/praxis/rust-toolchain.toml.bak"
fi

if [[ "${STAGE_ONLY:-0}" == 1 ]]; then echo "$CTX"; exit 0; fi
podman build -t "$IMAGE" -f "$CTX/Containerfile.praxis" "$CTX"
echo "built $IMAGE"
