#!/usr/bin/env bash
# Ordered embedding-migration batch:
# preflight -> reindex -> search -> phase2 -> restore -> final_search.
#
# The whole sequence is one command so nothing can interleave and search can
# never run before article 358 has been re-indexed under the new generation
# condition. This script never touches the database schema: the schema is
# applied earlier by the orchestrator and deletes nothing, so the preflight in
# the batch is still the first thing that can decide the index is safe to touch.
#
# The batch also does not end at Phase 2, which leaves its last measured
# candidate in the index. The runtime baseline is written back and searched
# again, so the state the run leaves behind is the state it verified.
#
# WordPress is not contacted. runtime.env is sourced to load the configuration;
# it is never modified, and neither its contents nor any secret value reaches
# stdout, stderr, the evidence or GitHub.
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to run the migration batch on unexpected host: $(hostname)" >&2
  exit 1
fi
if [[ "$#" -lt 2 || "$#" -gt 3 ]]; then
  echo "Usage: $0 TARGET_GIT_COMMIT RUN_ID [ARTICLE_ID]" >&2
  exit 2
fi
target_commit="$1"
run_id="$2"
article_id="${3:-}"
if [[ ! "$target_commit" =~ ^[0-9a-f]{40}$ ]]; then
  echo "TARGET_GIT_COMMIT must be a full lowercase commit SHA" >&2
  exit 2
fi
if [[ ! "$run_id" =~ ^[A-Za-z0-9._-]{1,128}$ ]]; then
  echo "RUN_ID must be a short identifier without separators" >&2
  exit 2
fi
if [[ -n "$article_id" && ! "$article_id" =~ ^[0-9]{1,18}$ ]]; then
  echo "ARTICLE_ID must be a positive integer" >&2
  exit 2
fi

set -a
source /opt/arbw-poc/runtime.env
set +a

if [[ -z "${ARBW_EMBEDDING_MODEL_DIGEST:-}" || "${ARBW_EMBEDDING_MODEL_DIGEST}" == "CHANGE_ME" ]]; then
  echo "ARBW_EMBEDDING_MODEL_DIGEST is not pinned in the runtime configuration" >&2
  exit 1
fi
if [[ -z "${ARBW_EMBEDDING_URL:-}" ]]; then
  echo "ARBW_EMBEDDING_URL is not set in the runtime configuration" >&2
  exit 1
fi
echo "ARBW_EMBEDDING_URL=configured"
echo "ARBW_EMBEDDING_MODEL_DIGEST=configured"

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

arguments=(
  --evidence "$evidence_dir/migration-$run_id.json"
  --run-id "$run_id"
  --target-git-commit "$target_commit"
  --vm-state "$vm_state_file"
)
if [[ -n "$article_id" ]]; then
  arguments+=(--article-id "$article_id")
fi

exec /opt/arbw-poc/.venv/bin/python -m arbw_poc.migration_batch "${arguments[@]}"
