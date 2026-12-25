#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to install on unexpected host: $(hostname)" >&2
  exit 1
fi

venv_path=/opt/arbw-poc/.venv
if [[ "$venv_path" != "/opt/arbw-poc/.venv" || ! -d /opt/arbw-poc ]]; then
  echo "Unsafe venv target" >&2
  exit 1
fi

# Reusing an existing environment can retain packages outside the lock.
if [[ -e "$venv_path" ]]; then
  rm -rf -- "$venv_path"
fi
python3 -m venv "$venv_path"

python_bin="$venv_path/bin/python"
lock_file=/opt/arbw-poc/poc/requirements.lock
"$python_bin" -m pip install --no-deps --only-binary=:all: --requirement "$lock_file"
"$python_bin" -m pip install --no-deps --no-build-isolation --editable /opt/arbw-poc
"$python_bin" -m pip check
"$python_bin" /opt/arbw-poc/poc/scripts/verify_lock.py \
  --lock "$lock_file" \
  --pyproject /opt/arbw-poc/pyproject.toml \
  --installed
