#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to initialize unexpected host: $(hostname)" >&2
  exit 1
fi

runtime_file=/opt/arbw-poc/runtime.env
if [[ -e "$runtime_file" ]]; then
  echo "Refusing to overwrite existing runtime configuration" >&2
  exit 1
fi

umask 077
db_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
cat >"$runtime_file" <<EOF
ARBW_DATABASE_DSN=postgresql://arbw_poc:${db_password}@127.0.0.1:5432/arbw_poc
ARBW_DB_PASSWORD=${db_password}
ARBW_EMBEDDING_URL=http://127.0.0.1:11434
ARBW_EMBEDDING_TIMEOUT_SECONDS=10
ARBW_MODEL_ID=qwen3-embedding:0.6b
ARBW_EMBEDDING_MODEL_DIGEST=CHANGE_ME
ARBW_EMBEDDING_DIMENSIONS=1024
ARBW_CHUNK_SIZE=800
ARBW_CHUNK_OVERLAP=0
ARBW_SEARCH_LIMIT=5
ARBW_CONFIG_ID=chunk800-overlap0-limit5
EOF

source "$runtime_file"
export ARBW_DB_PASSWORD
bash /opt/arbw-poc/poc/scripts/configure_database.sh
unset ARBW_DB_PASSWORD db_password
echo "Runtime configuration and database initialized"

echo "Set ARBW_EMBEDDING_URL to the kuro-pc Ollama endpoint and"
echo "ARBW_EMBEDDING_MODEL_DIGEST to the pinned model digest before running."
