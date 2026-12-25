#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to start services on unexpected host: $(hostname)" >&2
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
run_dir=/opt/arbw-poc/run
mkdir -p "$run_dir"

start_service() {
  local name="$1"
  local app="$2"
  local port="$3"
  local pid_file="$run_dir/$name.pid"
  local log_file="$run_dir/$name-$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
  if [[ -f "$pid_file" ]] && kill -0 "$(cat "$pid_file")" 2>/dev/null; then
    echo "$name is already running"
    return
  fi
  nohup /opt/arbw-poc/.venv/bin/uvicorn "$app" \
    --host 127.0.0.1 --port "$port" --no-access-log \
    >"$log_file" 2>&1 &
  echo "$!" >"$pid_file"
}

wait_for_health() {
  local name="$1"
  local port="$2"
  local attempts="$3"
  for _ in $(seq 1 "$attempts"); do
    if curl --silent --fail "http://127.0.0.1:$port/health" >/dev/null; then
      echo "$name is ready"
      return
    fi
    sleep 2
  done
  echo "$name failed readiness" >&2
  exit 1
}

# Embedding runs on the kuro-pc Ollama host, not in this VM. ARBW is the only
# service started here; the remote endpoint is checked by the migration preflight.
start_service arbw arbw_poc.app:app 18080
wait_for_health arbw 18080 15
