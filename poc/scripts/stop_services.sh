#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to stop services on unexpected host: $(hostname)" >&2
  exit 1
fi

run_dir=/opt/arbw-poc/run
for name in arbw; do
  pid_file="$run_dir/$name.pid"
  [[ -f "$pid_file" ]] || continue
  pid="$(cat "$pid_file")"
  if kill -0 "$pid" 2>/dev/null; then
    command_line="$(tr '\0' ' ' <"/proc/$pid/cmdline")"
    if [[ "$command_line" != *"arbw_poc."* ]]; then
      echo "Refusing to stop unexpected process in $pid_file" >&2
      exit 1
    fi
    kill "$pid"
  fi
  rm -f "$pid_file"
done
