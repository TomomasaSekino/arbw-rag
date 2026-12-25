#!/usr/bin/env bash
# Phase 2 step 5: measure every DOPEN-01 candidate against the real Embedding
# service and pgvector, using the article snapshot already stored by ingest.
# WordPress is not contacted. runtime.env is sourced to load the configuration;
# it is never modified, and neither its contents nor any secret value reaches
# stdout, stderr, the evidence or GitHub.
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to run the Phase 2 measurement on unexpected host: $(hostname)" >&2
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
  --evidence "$evidence_dir/phase2-$run_id.json"
  --run-id "$run_id"
  --target-git-commit "$target_commit"
  --vm-state "$vm_state_file"
  # Chunk identity for filling gold_chunks. Stays on Luna; it is not collected
  # with the evidence and is never committed.
  --gold-scaffold "$evidence_dir/gold-scaffold-$run_id.json"
)
if [[ -n "$article_id" ]]; then
  arguments+=(--article-id "$article_id")
fi

exec /opt/arbw-poc/.venv/bin/python -m arbw_poc.phase2_runner "${arguments[@]}"
