#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to validate runtime on unexpected host: $(hostname)" >&2
  exit 1
fi

runtime_file=/opt/arbw-poc/runtime.env
if [[ ! -f "$runtime_file" ]]; then
  echo "Runtime configuration is missing" >&2
  exit 1
fi

set -a
source "$runtime_file"
set +a
source /opt/arbw-poc/poc/scripts/runtime_config.sh

arbw_require_runtime_config
arbw_effective_config_id >/dev/null
echo "Runtime configuration preflight passed (values redacted)"
