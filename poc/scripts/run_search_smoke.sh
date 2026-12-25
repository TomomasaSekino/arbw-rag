#!/usr/bin/env bash
# Phase 1 search-path smoke: Query -> query Embedding -> pgvector -> top hit.
# It queries the article production ingest already stored and never writes to
# the database, so it does not re-run WordPress or ingest.
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to run the search smoke on unexpected host: $(hostname)" >&2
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
source /opt/arbw-poc/poc/scripts/runtime_config.sh
effective_config_id="$(arbw_effective_config_id)"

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
  --evidence "$evidence_dir/search-$run_id.json"
  --run-id "$run_id"
  --target-git-commit "$target_commit"
  --config-id "$effective_config_id"
  --vm-state "$vm_state_file"
)
if [[ -n "$article_id" ]]; then
  arguments+=(--article-id "$article_id")
fi

# Read-only: one SELECT to identify the target article, then one search request.
exec /opt/arbw-poc/.venv/bin/python -m arbw_poc.search_smoke "${arguments[@]}"
