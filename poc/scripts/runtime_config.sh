#!/usr/bin/env bash

arbw_require_runtime_config() {
  local name
  local required=(
    ARBW_DATABASE_DSN
    ARBW_DB_PASSWORD
    ARBW_EMBEDDING_URL
    ARBW_MODEL_ID
    ARBW_EMBEDDING_MODEL_DIGEST
    ARBW_EMBEDDING_DIMENSIONS
    ARBW_CHUNK_SIZE
    ARBW_CHUNK_OVERLAP
    ARBW_SEARCH_LIMIT
  )

  for name in "${required[@]}"; do
    if [[ -z "${!name:-}" ]]; then
      printf 'Missing required runtime configuration: %s\n' "$name" >&2
      return 1
    fi
  done
}

arbw_effective_config_id() {
  local name
  for name in ARBW_CHUNK_SIZE ARBW_CHUNK_OVERLAP ARBW_SEARCH_LIMIT; do
    if [[ -z "${!name:-}" ]]; then
      printf 'Missing config ID input: %s\n' "$name" >&2
      return 1
    fi
  done

  local canonical_id
  canonical_id="chunk${ARBW_CHUNK_SIZE}-overlap${ARBW_CHUNK_OVERLAP}-limit${ARBW_SEARCH_LIMIT}"
  if [[ "${ARBW_CONFIG_ID+x}" == x ]]; then
    if [[ "$ARBW_CONFIG_ID" != "$canonical_id" ]]; then
      echo "ARBW_CONFIG_ID does not match the effective runtime configuration" >&2
      return 1
    fi
  fi
  printf '%s\n' "$canonical_id"
}
