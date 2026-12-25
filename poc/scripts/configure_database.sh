#!/usr/bin/env bash
set -euo pipefail

if [[ "$(hostname)" != "lima-arbw-poc" ]]; then
  echo "Refusing to configure unexpected host: $(hostname)" >&2
  exit 1
fi

: "${ARBW_DB_PASSWORD:?ARBW_DB_PASSWORD must be injected through the environment}"

schema_file=/opt/arbw-poc/poc/sql/schema.sql
if [[ ! -r "$schema_file" ]]; then
  echo "Schema is not readable by the VM execution user: $schema_file" >&2
  exit 1
fi

sudo -u postgres psql --set ON_ERROR_STOP=1 --set password="$ARBW_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE arbw_poc LOGIN PASSWORD %L', :'password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'arbw_poc')\gexec
SELECT 'CREATE DATABASE arbw_poc OWNER arbw_poc'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'arbw_poc')\gexec
SQL

sudo -u postgres psql --set ON_ERROR_STOP=1 --dbname arbw_poc <"$schema_file"

sudo -u postgres psql --set ON_ERROR_STOP=1 --dbname arbw_poc <<'SQL'
ALTER TABLE articles OWNER TO arbw_poc;
ALTER TABLE chunks OWNER TO arbw_poc;
SQL
