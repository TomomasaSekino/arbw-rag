#!/bin/bash
# ARBW: inspect legacy Lima arbw-db for migration decisions.
# Optional --archive captures old DB dumps; it is NOT a new-system restore
# mechanism. WordPress is the article source of truth.
#
# Run by a human on luna as luna-user. See
# docs/implementation/ARBW_LEGACY_LIMA_BACKUP_20261112.md.
#
# Does not start/stop or change any VM, container or database.
# Neither old n8n credentials nor workflow exports are migration prerequisites.
# Output stays on the luna host (mode 0700) and is never committed to Git.
# macOS ships bash 3.2, so no bash 4 features are used.
set -Eeuo pipefail
umask 077

LIMACTL="${LIMACTL:-/opt/local/bin/limactl}"
VM=n8n
DEST_ROOT="${ARBW_LEGACY_BACKUP_ROOT:-$HOME/arbw-legacy-backup}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$DEST_ROOT/$STAMP"

fail() {
  printf '%s\n' "$1" >&2
  exit "${2:-1}"
}

# Default: metadata/count/migration inspection only; --archive enables
# old DB dumps and role definitions. Neither mode touches new native PostgreSQL.
if [[ $# -eq 0 ]]; then
  MODE=inventory
elif [[ $# -eq 1 && "$1" == "--archive" ]]; then
  MODE=archive
else
  fail ARBW_BACKUP_USAGE_EXPECTED_OPTIONAL_ARCHIVE 2
fi

# Arguments to the guest are plain tokens only: some limactl versions join
# them into a remote shell line without quoting. Anything with spaces or
# quotes goes in through stdin instead.
guest() {
  "$LIMACTL" shell "$VM" "$@"
}

[[ "$(uname -s)" == Darwin ]] || fail ARBW_BACKUP_REFUSED_NOT_MACOS 2
[[ "$(id -un)" == luna-user ]] || fail ARBW_BACKUP_REFUSED_USER_MUST_BE_luna-user 2
[[ -x "$LIMACTL" ]] || fail ARBW_BACKUP_REFUSED_LIMACTL_UNAVAILABLE 2

command -v python3 >/dev/null 2>&1 || fail ARBW_BACKUP_REFUSED_PYTHON3_UNAVAILABLE 2
vm_status="$("$LIMACTL" list --json | python3 -c '
import json
import sys

raw = sys.stdin.read().strip()
try:
    obj = json.loads(raw)
    items = obj if isinstance(obj, list) else [obj]
except (ValueError, TypeError):
    try:
        items = [json.loads(line) for line in raw.splitlines() if line.strip()]
    except (ValueError, TypeError):
        sys.exit(2)
for vm in items:
    if isinstance(vm, dict) and vm.get("name") == "n8n":
        print(vm.get("status", ""))
        break
' )" || fail ARBW_BACKUP_REFUSED_VM_LIST_UNREADABLE 3
[[ "$vm_status" == Running ]] \
  || fail "ARBW_BACKUP_REFUSED_VM_NOT_RUNNING vm=$VM (this script never starts a VM)" 3

for container in arbw-db; do
  running="$(guest docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null || true)"
  [[ "$running" == true ]] \
    || fail "ARBW_BACKUP_REFUSED_CONTAINER_NOT_RUNNING container=$container" 3
done

mkdir -p "$DEST_ROOT"
chmod 700 "$DEST_ROOT"
mkdir "$DEST"
printf 'ARBW_BACKUP_DEST=%s\n' "$DEST"

# 1. VM inventory (names and states only).
"$LIMACTL" list >"$DEST/lima_list.txt"

# 2. arbw-db: every non-template database except postgres, plus role
#    definitions without passwords.
guest docker exec -i -u postgres arbw-db psql -X -qAt -v ON_ERROR_STOP=1 -d postgres \
  >"$DEST/databases.txt" <<'SQL'
SELECT datname FROM pg_database
WHERE NOT datistemplate AND datname <> 'postgres'
ORDER BY 1;
SQL
[[ -s "$DEST/databases.txt" ]] || fail ARBW_BACKUP_NO_DATABASE 4

if [[ "$MODE" == archive ]]; then
  guest docker exec -u postgres arbw-db pg_dumpall --globals-only --no-role-passwords \
    >"$DEST/db_globals.sql" </dev/null
fi

while IFS= read -r db; do
  [[ "$db" =~ ^[A-Za-z0-9_]+$ ]] || fail "ARBW_BACKUP_UNEXPECTED_DATABASE_NAME" 4
  # </dev/null: limactl shell (ssh) would otherwise read the database list.
  if [[ "$MODE" == archive ]]; then
    guest docker exec -u postgres arbw-db pg_dump -Fc -d "$db" >"$DEST/db_$db.dump" </dev/null
  fi
  # Aggregate-only inventory in a READ ONLY transaction: versions, extensions,
  # applied migrations and row counts. No article content is selected.
  guest docker exec -i -u postgres arbw-db psql -X -qAt -v ON_ERROR_STOP=1 -d "$db" \
    >"$DEST/inventory_$db.txt" <<'SQL'
BEGIN READ ONLY;
SELECT 'server_version|' || current_setting('server_version');
SELECT 'extension|' || extname || '|' || extversion FROM pg_extension ORDER BY extname;
SELECT to_regclass('arbw.schema_migration') IS NOT NULL AS has_migration \gset
\if :has_migration
SELECT 'migration|' || migration_id || '|' || applied_at FROM arbw.schema_migration ORDER BY migration_id;
\endif
SELECT 'rows|' || table_schema || '.' || table_name || '|' ||
       (xpath('/row/c/text()',
              query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name),
                           false, true, '')))[1]::text
FROM information_schema.tables
WHERE table_type = 'BASE TABLE'
  AND table_schema NOT IN ('pg_catalog', 'information_schema')
ORDER BY table_schema, table_name;
COMMIT;
SQL
done <"$DEST/databases.txt"

# Old n8n exports, credential keys and execution histories are intentionally
# excluded: new shared n8n already has the WordPress credential, and the ARBW
# workflow is being rebuilt for the native macOS DB/worker.

# 3. Integrity manifest.
(cd "$DEST" && shasum -a 256 -- * >SHA256SUMS)
chmod 600 "$DEST"/*

# 4. Safe summary: file sizes, hashes and aggregate counts only.
printf '\n== files ==\n'
(cd "$DEST" && for f in *; do
  [[ -f "$f" ]] || continue
  printf '%s %s\n' "$(stat -f '%z' "$f")" "$f"
done)
printf '\n== sha256 ==\n'
cat "$DEST/SHA256SUMS"
printf '\n== lima ==\n'
awk '{print $1, $2}' "$DEST/lima_list.txt"
while IFS= read -r db; do
  printf '\n== database %s ==\n' "$db"
  cat "$DEST/inventory_$db.txt"
done <"$DEST/databases.txt"
printf '\nARBW_BACKUP_DONE mode=%s dest=%s\n' "$MODE" "$DEST"
