#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to bootstrap unexpected host: $(hostname)" >&2
  exit 1
fi

sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  ca-certificates curl git build-essential \
  python3 python3-venv python3-dev \
  postgresql postgresql-contrib postgresql-server-dev-all

PGVECTOR_COMMIT="778dacf20c07caf904557a88705142631818d8cb"
work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT
git clone --filter=blob:none https://github.com/pgvector/pgvector.git "$work_dir/pgvector"
git -C "$work_dir/pgvector" checkout "$PGVECTOR_COMMIT"
make -C "$work_dir/pgvector"
sudo make -C "$work_dir/pgvector" install

sudo install -d -o "$(id -u)" -g "$(id -g)" /opt/arbw-poc
sudo install -d -o "$(id -u)" -g "$(id -g)" /var/lib/arbw-poc/model-cache
sudo install -d -o postgres -g postgres /var/lib/arbw-poc/articles
sudo chmod 0700 /var/lib/arbw-poc/articles
