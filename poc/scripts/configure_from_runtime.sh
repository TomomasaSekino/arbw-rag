#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to configure unexpected host: $(hostname)" >&2
  exit 1
fi

runtime_file=/opt/arbw-poc/runtime.env
if [[ ! -f "$runtime_file" ]]; then
  echo "Runtime configuration is missing" >&2
  exit 1
fi

source "$runtime_file"
export ARBW_DB_PASSWORD
exec bash /opt/arbw-poc/poc/scripts/configure_database.sh
