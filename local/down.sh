#!/usr/bin/env bash
# down.sh -- stop and remove the containers local/up.sh started.
#
# Selects by LABEL, not by name: a name filter like ^hcsr- would also match
# unrelated containers (it once deleted a kind node called hcsr-control-plane).
set -euo pipefail
ids=$(podman ps -aq --filter label=io.hcsr.stack=local)
if [[ -n "$ids" ]]; then podman rm -f $ids >/dev/null; fi
[[ "${1:-}" == "--quiet" ]] || echo "[down] removed the local stack (network 'hcsr' and images kept)"
