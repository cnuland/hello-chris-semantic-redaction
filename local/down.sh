#!/usr/bin/env bash
# down.sh -- stop and remove every container local/up.sh started.
set -euo pipefail
ids=$(podman ps -aq --filter name='^hcsr-')
if [[ -n "$ids" ]]; then podman rm -f $ids >/dev/null; fi
[[ "${1:-}" == "--quiet" ]] || echo "[down] removed hcsr-* containers (network 'hcsr' and images kept)"
