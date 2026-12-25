#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to run smoke test on unexpected host: $(hostname)" >&2
  exit 1
fi

set -a
source /opt/arbw-poc/runtime.env
set +a
source /opt/arbw-poc/poc/scripts/runtime_config.sh
effective_config_id="$(arbw_effective_config_id)"
if [[ "$#" -ne 1 ]]; then
  echo "Usage: $0 TARGET_GIT_COMMIT" >&2
  exit 2
fi
if [[ ! -f /opt/arbw-poc/host-snapshot.json ]]; then
  echo "Luna host snapshot is missing" >&2
  exit 1
fi
exec /opt/arbw-poc/.venv/bin/python /opt/arbw-poc/poc/scripts/smoke_path.py \
  --evidence /opt/arbw-poc/run/smoke-path.json \
  --target-git-commit "$1" \
  --config-id "$effective_config_id" \
  --host-snapshot /opt/arbw-poc/host-snapshot.json
