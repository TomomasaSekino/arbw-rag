#!/usr/bin/env bash
# Isolated, disposable PostgreSQL 16+pgvector for ARBW CI on macOS.
# Run as a dedicated, unprivileged CI runner user; never as the production DB owner.
set -euo pipefail

PG_BIN=/opt/local/lib/postgresql16/bin
for cmd in initdb pg_ctl createdb psql; do
  test -x "$PG_BIN/$cmd" || { echo "Missing $PG_BIN/$cmd" >&2; exit 1; }
done
test "$(uname -s)" = Darwin
test "$(id -u)" -ne 0
test "$(id -un)" != "_arbw_pg"
test "${RUNNER_NAME:-}" = "luna-arbw-ci-macos"
test -z "${N8N_DEPLOY_API_KEY:-}"
test -z "${ARBW_TEST_POSTGRES_DSN:-}"
test -n "${RUNNER_TEMP:-}"
test -d "$RUNNER_TEMP"
test ! -L "$RUNNER_TEMP"

# These directories belong exclusively to this job. Never use the production
# /opt/local/var/db/arbw-pg16/data cluster or its socket/port 5433.
umask 077
ROOT="$(mktemp -d "$RUNNER_TEMP/arbw-pg-ci.XXXXXXXX")"
DATA="$ROOT/data"
SOCKET="$ROOT/socket"
SOCKET_ROOT=""
PORT=55433
# macOS AF_UNIX sun_path allows at most 104 bytes including the NUL byte.
# Keep the socket in a separate 0700 /tmp directory only if RUNNER_TEMP is too long.
SOCKET_FILENAME="/.s.PGSQL.$PORT"
if [ "$(printf %s "${SOCKET}${SOCKET_FILENAME}" | LC_ALL=C wc -c | tr -d " ")" -ge 104 ]; then
  SOCKET_ROOT="$(mktemp -d /tmp/arbw-pg-ci.XXXXXXXX)"
  chmod 700 "$SOCKET_ROOT"
  SOCKET="$SOCKET_ROOT"
else
  mkdir -m 700 "$SOCKET"
fi
cleanup() {
  status=$?
  trap - EXIT
  if [ -f "$DATA/postmaster.pid" ]; then
    "$PG_BIN/pg_ctl" -D "$DATA" -m immediate -w stop >&2 || true
  fi
  rm -rf -- "$ROOT"
  if [ -n "$SOCKET_ROOT" ]; then rm -rf -- "$SOCKET_ROOT"; fi
  exit "$status"
}
trap cleanup EXIT

"$PG_BIN/initdb" -D "$DATA" -A trust -E UTF8 --locale=en_US.UTF-8 --no-instructions >/dev/null
if ! "$PG_BIN/pg_ctl" -D "$DATA" -l "$ROOT/postgres.log" -o "-c listen_addresses='' -c unix_socket_directories='$SOCKET' -c port=$PORT -c max_connections=30 -c shared_buffers=64MB -c fsync=off" -w start >/dev/null; then
  echo "Isolated PostgreSQL startup failed:" >&2
  if [ -f "$ROOT/postgres.log" ]; then cat "$ROOT/postgres.log" >&2; fi
  exit 1
fi
"$PG_BIN/createdb" -h "$SOCKET" -p "$PORT" arbw_test
test "$("$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -h "$SOCKET" -p "$PORT" -d arbw_test -Atc "SHOW server_encoding")" = UTF8
"$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -h "$SOCKET" -p "$PORT" -d arbw_test -Atc "CREATE EXTENSION vector; SELECT extversion FROM pg_extension WHERE extname='vector';"
export ARBW_TEST_POSTGRES_DSN="postgresql:///arbw_test?host=$SOCKET&port=$PORT"
echo "ARBW_CI_ISOLATED_PG16_READY"

# A command is always required so cleanup runs after tests, even on failure.
test "$#" -gt 0
"$@"
