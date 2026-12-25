#!/usr/bin/env bash
# Diagnostic minimal-path smoke: WordPress -> normalize -> chunk -> one embedding.
# It embeds only the first chunk and never writes to PostgreSQL, so it isolates
# the boundary without running the production ingest path.
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to run the minimal smoke on unexpected host: $(hostname)" >&2
  exit 1
fi
if [[ "$#" -ne 2 ]]; then
  echo "Usage: $0 TARGET_GIT_COMMIT RUN_ID" >&2
  exit 2
fi
target_commit="$1"
run_id="$2"
if [[ ! "$target_commit" =~ ^[0-9a-f]{40}$ ]]; then
  echo "TARGET_GIT_COMMIT must be a full lowercase commit SHA" >&2
  exit 2
fi
if [[ ! "$run_id" =~ ^[A-Za-z0-9._-]{1,128}$ ]]; then
  echo "RUN_ID must be a short identifier without separators" >&2
  exit 2
fi

set -a
source /opt/arbw-poc/runtime.env
set +a
source /opt/arbw-poc/poc/scripts/runtime_config.sh
effective_config_id="$(arbw_effective_config_id)"

if [[ -z "${ARBW_WORDPRESS_BASE_URL:-}" ]]; then
  echo "ARBW_WORDPRESS_BASE_URL is not set in the arbw-poc runtime configuration" >&2
  exit 1
fi
host_snapshot=/opt/arbw-poc/host-snapshot.json
if [[ ! -f "$host_snapshot" ]]; then
  echo "Luna host snapshot is missing" >&2
  exit 1
fi

umask 077
evidence_dir=/opt/arbw-poc/run/wordpress-real-article
mkdir -p "$evidence_dir"
vm_state_file="$evidence_dir/vm-state-$run_id.json"
/opt/arbw-poc/.venv/bin/python - "$host_snapshot" "$vm_state_file" <<'ARBW_VM_STATE'
import json
from pathlib import Path
import sys

snapshot = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
Path(sys.argv[2]).write_text(
    json.dumps(snapshot["vm_state"], indent=2, sort_keys=True), encoding="utf-8"
)
ARBW_VM_STATE

# Read-only against WordPress: one GET, one embedding of the first chunk, and no
# database write at all.
exec /opt/arbw-poc/.venv/bin/python -m arbw_poc.minimal_smoke \
  --evidence "$evidence_dir/minimal-$run_id.json" \
  --run-id "$run_id" \
  --target-git-commit "$target_commit" \
  --config-id "$effective_config_id" \
  --vm-state "$vm_state_file"
