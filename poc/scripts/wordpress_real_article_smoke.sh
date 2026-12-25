#!/usr/bin/env bash
# Luna host orchestrator for the WordPress read-only real-article smoke.
#
# The safety and cleanup contract mirrors poc/scripts/human_verify.sh: only
# ARBW-dedicated services and the arbw-poc VM are ever started or stopped, the
# aixiac and ASFNPS poc VMs are never touched, and a trap performs cleanup on
# every exit path. The synthetic smoke orchestrator is intentionally left
# unmodified so its established contract cannot regress.
set -Eeuo pipefail

SELF_TEST_MODE=0
REQUESTED_TARGET_COMMIT=""
if [[ "${1:-}" == "--self-test-cleanup" \
  && "${ARBW_WORDPRESS_SMOKE_SELF_TEST:-}" == "1" ]]; then
  SELF_TEST_MODE=1
  readonly LIMACTL="${ARBW_WORDPRESS_SMOKE_LIMACTL:?self-test limactl is required}"
elif [[ "$#" -ge 1 && "$#" -le 2 && "$1" =~ ^[0-9a-f]{40}$ ]]; then
  if [[ "${GITHUB_ACTIONS:-}" != "true" ]]; then
    echo "WordPress Real Article Smoke must be started by GitHub Actions" >&2
    exit 2
  fi
  REQUESTED_TARGET_COMMIT="$1"
  SMOKE_MODE="${2:-minimal}"
  case "$SMOKE_MODE" in
    minimal | search | phase2 | migrate | full) ;;
    *)
      echo "Usage: $0 TARGET_COMMIT [minimal|search|phase2|migrate|full]" >&2
      exit 2
      ;;
  esac
  readonly LIMACTL="/opt/local/bin/limactl"
else
  echo "Usage: $0 TARGET_COMMIT [minimal|search|phase2|migrate|full]" >&2
  exit 2
fi
SMOKE_MODE="${SMOKE_MODE:-minimal}"

readonly VERIFICATION_LABEL="WORDPRESS REAL ARTICLE SMOKE"
readonly LOG_PREFIX="arbw-wordpress-real-article-smoke"
readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
readonly REPOSITORY_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd -P)"
readonly SESSION_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
readonly RUN_ID="wp-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-0}-${SESSION_ID}"
readonly LOG_DIR="/tmp/${LOG_PREFIX}-${SESSION_ID}"
readonly LOG_FILE="$LOG_DIR/run.log"
readonly WORK_DIR="$(mktemp -d "/tmp/${LOG_PREFIX}-${SESSION_ID}.XXXXXX")"
readonly BASELINE_FILE="$WORK_DIR/lima-baseline.jsonl"
readonly CURRENT_LIMA_FILE="$WORK_DIR/lima-current.jsonl"
readonly FINAL_LIMA_FILE="$WORK_DIR/lima-final.jsonl"
readonly HOST_SNAPSHOT="$WORK_DIR/host-snapshot.json"
readonly SOURCE_STAGE="$WORK_DIR/source"
readonly SOURCE_ARCHIVE="$WORK_DIR/source.tar"
readonly EXISTING_RUN_STAGE="$WORK_DIR/existing-run"
readonly EVIDENCE_ROOT="${ARBW_WORDPRESS_SMOKE_EVIDENCE_ROOT:-$HOME/arbw-poc-evidence/wordpress-real-article}"
readonly EVIDENCE_DIR="$EVIDENCE_ROOT/$RUN_ID"
readonly REMOTE_SOURCE_ARCHIVE="/tmp/arbw-source-${SESSION_ID}.tar"
readonly REMOTE_EXISTING_RUN_ARCHIVE="/tmp/arbw-existing-run-${SESSION_ID}.tar"
readonly REMOTE_RUNTIME_HASH="/tmp/arbw-runtime-${SESSION_ID}.sha256"
if [[ "$SMOKE_MODE" == "minimal" ]]; then
  # Diagnostic: WordPress -> normalize -> chunk -> one embedding, no database write.
  readonly GUEST_SMOKE_SCRIPT="run_minimal_smoke.sh"
  readonly EVIDENCE_KIND="minimal"
  readonly EVIDENCE_FILE="$EVIDENCE_DIR/minimal.json"
  readonly REMOTE_EVIDENCE_FILE="/opt/arbw-poc/run/wordpress-real-article/minimal-${RUN_ID}.json"
elif [[ "$SMOKE_MODE" == "migrate" ]]; then
  # Ordered embedding migration, one batch:
  # preflight, reindex, search, phase2, restore, final search. The database
  # schema applied in phase 4 only widens a column, so a failed preflight here
  # leaves the existing index intact.
  readonly GUEST_SMOKE_SCRIPT="run_migration_batch.sh"
  readonly EVIDENCE_KIND="migration"
  readonly EVIDENCE_FILE="$EVIDENCE_DIR/migration.json"
  readonly REMOTE_EVIDENCE_FILE="/opt/arbw-poc/run/wordpress-real-article/migration-${RUN_ID}.json"
elif [[ "$SMOKE_MODE" == "phase2" ]]; then
  # Phase 2 step 5: measure every DOPEN-01 candidate against the stored article.
  readonly GUEST_SMOKE_SCRIPT="run_phase2_measurement.sh"
  readonly EVIDENCE_KIND="phase2"
  readonly EVIDENCE_FILE="$EVIDENCE_DIR/phase2.json"
  readonly REMOTE_EVIDENCE_FILE="/opt/arbw-poc/run/wordpress-real-article/phase2-${RUN_ID}.json"
elif [[ "$SMOKE_MODE" == "search" ]]; then
  # Phase 1 search path over already ingested data. No WordPress, no write.
  readonly GUEST_SMOKE_SCRIPT="run_search_smoke.sh"
  readonly EVIDENCE_KIND="search"
  readonly EVIDENCE_FILE="$EVIDENCE_DIR/search.json"
  readonly REMOTE_EVIDENCE_FILE="/opt/arbw-poc/run/wordpress-real-article/search-${RUN_ID}.json"
else
  # Full production ingest path for one article.
  readonly GUEST_SMOKE_SCRIPT="run_wordpress_smoke.sh"
  readonly EVIDENCE_KIND="ingest"
  readonly EVIDENCE_FILE="$EVIDENCE_DIR/ingest.json"
  readonly REMOTE_EVIDENCE_FILE="/opt/arbw-poc/run/wordpress-real-article/ingest-${RUN_ID}.json"
fi
readonly SMOKE_MODE

CURRENT_PHASE="initialization"
CURRENT_COMMAND="initialize-log"
TARGET_COMMIT="unknown"
ARBW_VM_TOUCHED=0
ARBW_SERVICES_MAY_BE_RUNNING=0
ARBW_SMOKE_STARTED=0
EVIDENCE_COLLECTED=0
FINAL_CHECK_DONE=0

umask 077
mkdir -m 700 -p "$LOG_DIR"
touch "$LOG_FILE"
exec > >(tee -a "$LOG_FILE") 2>&1

phase() {
  CURRENT_PHASE="$1"
  CURRENT_COMMAND="phase-start"
  printf '\n[%s] %s\n' "$1" "$2"
}

run_safe() {
  local identifier="$1"
  shift
  CURRENT_COMMAND="$identifier"
  printf '[RUN] %s\n' "$identifier"
  "$@"
  printf '[OK] %s\n' "$identifier"
  CURRENT_COMMAND="idle"
}

require_equal() {
  local identifier="$1"
  local actual="$2"
  local expected="$3"
  CURRENT_COMMAND="$identifier"
  if [[ "$actual" != "$expected" ]]; then
    printf 'Expected %s but received %s\n' "$expected" "$actual" >&2
    return 1
  fi
  printf '[OK] %s\n' "$identifier"
  CURRENT_COMMAND="idle"
}

require_clean_checkout() {
  CURRENT_COMMAND="git-clean-check"
  if [[ -n "$(git status --porcelain)" ]]; then
    echo "Checkout must be clean before $VERIFICATION_LABEL" >&2
    return 1
  fi
  printf '[OK] %s\n' "$CURRENT_COMMAND"
  CURRENT_COMMAND="idle"
}

validate_lima() {
  local inventory="$1"
  local expected_arbw_status="$2"
  PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
    "$REPOSITORY_ROOT/poc/scripts/collect_luna_host.py" \
    --check-limactl-output "$inventory" \
    --poc-baseline "$BASELINE_FILE" \
    --expected-arbw-status "$expected_arbw_status"
}

archive_existing_run() {
  mkdir -m 700 "$EXISTING_RUN_STAGE"
  "$LIMACTL" shell arbw-poc bash -s -- "$REMOTE_EXISTING_RUN_ARCHIVE" <<'ARBW_GUEST'
set -euo pipefail
archive="$1"
test "$(hostname)" = lima-arbw-poc
test "$(realpath /opt/arbw-poc/run)" = /opt/arbw-poc/run
case "$archive" in /tmp/arbw-existing-run-*.tar) ;; *) exit 1 ;; esac
echo "Existing /opt/arbw-poc/run files:"
find /opt/arbw-poc/run -maxdepth 1 -type f \
  -printf '%P\t%s bytes\t%TY-%Tm-%TdT%TH:%TM:%TS%Tz\n' | LC_ALL=C sort
echo "Existing /opt/arbw-poc/run SHA-256 values:"
find /opt/arbw-poc/run -maxdepth 1 -type f -exec sha256sum {} + | LC_ALL=C sort
tar -C /opt/arbw-poc/run -cf "$archive" .
sha256sum "$archive"
ARBW_GUEST
  "$LIMACTL" copy "arbw-poc:${REMOTE_EXISTING_RUN_ARCHIVE}" \
    "$EXISTING_RUN_STAGE/run.tar"
  test -s "$EXISTING_RUN_STAGE/run.tar"
  mkdir -m 700 "$EXISTING_RUN_STAGE/files"
  tar -tf "$EXISTING_RUN_STAGE/run.tar"
  tar -xf "$EXISTING_RUN_STAGE/run.tar" -C "$EXISTING_RUN_STAGE/files"
  PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
    "$REPOSITORY_ROOT/poc/scripts/verify_no_sensitive_evidence.py" \
    "$EXISTING_RUN_STAGE/files"
}

protect_and_stage_source() {
  "$LIMACTL" copy "$SOURCE_ARCHIVE" "arbw-poc:${REMOTE_SOURCE_ARCHIVE}"
  "$LIMACTL" shell arbw-poc bash -s -- \
    "$REMOTE_SOURCE_ARCHIVE" "$REMOTE_RUNTIME_HASH" <<'ARBW_GUEST'
set -euo pipefail
archive="$1"
runtime_hash="$2"
test "$(hostname)" = lima-arbw-poc
test "$(realpath /opt/arbw-poc)" = /opt/arbw-poc
test -f /opt/arbw-poc/runtime.env
test -d /opt/arbw-poc/run
test -d /var/lib/arbw-poc/model-cache
case "$archive" in /tmp/arbw-source-*.tar) ;; *) exit 1 ;; esac
case "$runtime_hash" in /tmp/arbw-runtime-*.sha256) ;; *) exit 1 ;; esac
sha256sum /opt/arbw-poc/runtime.env >"$runtime_hash"
review=/tmp/arbw-source-review
case "$review" in /tmp/arbw-source-review) ;; *) exit 1 ;; esac
rm -rf -- "$review"
mkdir -m 700 "$review"
tar -xf "$archive" -C "$review"
(cd "$review" && { printf '%s\n' pyproject.toml; find poc -type f -print; } \
  | LC_ALL=C sort | diff -u source-manifest.txt -)
ARBW_GUEST
}

deploy_source() {
  "$LIMACTL" shell arbw-poc bash -s -- "$REMOTE_RUNTIME_HASH" <<'ARBW_GUEST'
set -euo pipefail
runtime_hash="$1"
test "$(hostname)" = lima-arbw-poc
test "$(realpath /opt/arbw-poc)" = /opt/arbw-poc
test -f /tmp/arbw-source-review/source-manifest.txt
rm -rf -- /opt/arbw-poc/poc
rm -f -- /opt/arbw-poc/pyproject.toml
cp -a /tmp/arbw-source-review/poc /opt/arbw-poc/poc
cp -a /tmp/arbw-source-review/pyproject.toml /opt/arbw-poc/pyproject.toml
(cd /opt/arbw-poc && { printf '%s\n' pyproject.toml; find poc -type f -print; } \
  | LC_ALL=C sort | diff -u /tmp/arbw-source-review/source-manifest.txt -)
sha256sum --check "$runtime_hash"
test -d /opt/arbw-poc/run
test -d /var/lib/arbw-poc/model-cache
ARBW_GUEST
}

confirm_runtime_unchanged() {
  "$LIMACTL" shell arbw-poc bash -s -- "$REMOTE_RUNTIME_HASH" <<'ARBW_GUEST'
set -euo pipefail
runtime_hash="$1"
test "$(hostname)" = lima-arbw-poc
case "$runtime_hash" in /tmp/arbw-runtime-*.sha256) ;; *) exit 1 ;; esac
sha256sum --check "$runtime_hash"
ARBW_GUEST
}

cleanup() {
  local original_exit="$?"
  local cleanup_failed=0
  local failure_phase="$CURRENT_PHASE"
  local failure_command="$CURRENT_COMMAND"
  trap - EXIT INT TERM HUP
  set +e

  # Best-effort diagnostics: rescue the allowlisted failure manifest while the
  # VM is still reachable. Never fatal, and never widens what may be printed.
  if [[ "$ARBW_SMOKE_STARTED" -eq 1 && "$EVIDENCE_COLLECTED" -ne 1 ]]; then
    echo "[CLEANUP] Rescue failed-run evidence"
    if mkdir -m 700 -p "$EVIDENCE_DIR" \
      && "$LIMACTL" copy "arbw-poc:${REMOTE_EVIDENCE_FILE}" "$EVIDENCE_FILE"; then
      PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
        "$REPOSITORY_ROOT/poc/scripts/verify_wordpress_evidence.py" \
        --expected-commit "$TARGET_COMMIT" --expected-articles 1 \
        --kind "$EVIDENCE_KIND" --allow-failed-run "$EVIDENCE_FILE" \
        || echo "[CLEANUP] failed-run evidence could not be verified"
    else
      echo "[CLEANUP] failed-run evidence is unavailable"
    fi
  fi

  if [[ "$ARBW_SERVICES_MAY_BE_RUNNING" -eq 1 ]]; then
    echo "[CLEANUP] Stop ARBW-dedicated services"
    "$LIMACTL" shell arbw-poc bash \
      /opt/arbw-poc/poc/scripts/stop_services.sh || cleanup_failed=1
  fi
  if [[ "$ARBW_VM_TOUCHED" -eq 1 ]]; then
    echo "[CLEANUP] Stop arbw-poc VM"
    "$LIMACTL" stop arbw-poc || cleanup_failed=1
  fi

  if [[ "$FINAL_CHECK_DONE" -ne 1 ]]; then
    echo "[CLEANUP] Record final VM state"
    "$LIMACTL" list || cleanup_failed=1
    if [[ -s "$BASELINE_FILE" ]]; then
      "$LIMACTL" list aixiac poc arbw-poc --format=json >"$FINAL_LIMA_FILE" \
        || cleanup_failed=1
      if [[ -s "$FINAL_LIMA_FILE" ]]; then
        validate_lima "$FINAL_LIMA_FILE" Stopped || cleanup_failed=1
      fi
    fi
  fi

  if [[ "$original_exit" -eq 0 && "$cleanup_failed" -eq 0 ]]; then
    echo "$VERIFICATION_LABEL: PASS"
    echo "TARGET_COMMIT=$TARGET_COMMIT"
    echo "RUN_ID=$RUN_ID"
    echo "SMOKE_MODE=$SMOKE_MODE"
    echo "evidence=$EVIDENCE_FILE"
    echo "log=$LOG_FILE"
    echo "existing_run_backup=$EXISTING_RUN_STAGE"
    echo "EXIT_CODE=0"
    exit 0
  fi

  if [[ "$original_exit" -eq 0 ]]; then
    original_exit=1
    failure_phase="cleanup"
    failure_command="cleanup-final-state"
  fi
  echo "$VERIFICATION_LABEL: FAIL"
  echo "PHASE=$failure_phase"
  echo "COMMAND=$failure_command"
  echo "LOG=$LOG_FILE"
  echo "TARGET_COMMIT=$TARGET_COMMIT"
  echo "RUN_ID=$RUN_ID"
  echo "EXIT_CODE=$original_exit"
  [[ "$cleanup_failed" -eq 0 ]] || echo "CLEANUP=FAIL"
  exit "$original_exit"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

if [[ "$SELF_TEST_MODE" -eq 1 ]]; then
  CURRENT_PHASE="self-test-cleanup"
  CURRENT_COMMAND="injected-failure"
  ARBW_VM_TOUCHED=1
  ARBW_SERVICES_MAY_BE_RUNNING=1
  false
fi

cd "$REPOSITORY_ROOT"
echo "$VERIFICATION_LABEL started at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "log=$LOG_FILE"
echo "work_dir=$WORK_DIR"
echo "RUN_ID=$RUN_ID"

phase "1/8" "Verify Luna host, target commit, and VM baseline"
run_safe luna-python-present command -v python3
run_safe luna-python-runnable python3 -c \
  'import sys; print(sys.version.split()[0]); raise SystemExit(0)'
run_safe luna-python-version python3 -c \
  'import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] < (3, 15) else 1)'
run_safe luna-python-script-compatibility env PYTHONPATH="$REPOSITORY_ROOT/poc" \
  python3 -c \
  'import runpy, sys; [runpy.run_path(path) for path in sys.argv[1:]]' \
  "$REPOSITORY_ROOT/poc/scripts/collect_luna_host.py" \
  "$REPOSITORY_ROOT/poc/scripts/verify_wordpress_evidence.py" \
  "$REPOSITORY_ROOT/poc/scripts/verify_no_sensitive_evidence.py"
require_clean_checkout
TARGET_COMMIT="$(git rev-parse HEAD)"
require_equal git-target-head "$TARGET_COMMIT" "$REQUESTED_TARGET_COMMIT"
echo "TARGET_COMMIT=$TARGET_COMMIT"
run_safe lima-list-initial "$LIMACTL" list
CURRENT_COMMAND="lima-baseline-capture"
"$LIMACTL" list aixiac poc arbw-poc --format=json >"$BASELINE_FILE"
test -s "$BASELINE_FILE"
cat "$BASELINE_FILE"
CURRENT_COMMAND="lima-baseline-validation"
validate_lima "$BASELINE_FILE" Stopped
CURRENT_COMMAND="idle"

phase "2/8" "Prepare target commit source"
run_safe source-stage-create mkdir -m 700 "$SOURCE_STAGE"
CURRENT_COMMAND="source-archive-extract"
git archive "$TARGET_COMMIT" pyproject.toml poc | tar -xf - -C "$SOURCE_STAGE"
CURRENT_COMMAND="source-manifest-create"
git ls-tree -r --name-only "$TARGET_COMMIT" -- pyproject.toml poc \
  | LC_ALL=C sort >"$SOURCE_STAGE/source-manifest.txt"
CURRENT_COMMAND="source-manifest-verify"
(cd "$SOURCE_STAGE" && { printf '%s\n' pyproject.toml; find poc -type f -print; } \
  | LC_ALL=C sort | diff -u source-manifest.txt -)
run_safe source-archive-create tar -cf "$SOURCE_ARCHIVE" -C "$SOURCE_STAGE" \
  pyproject.toml poc source-manifest.txt

phase "3/8" "Start arbw-poc and protect existing runtime assets"
ARBW_VM_TOUCHED=1
run_safe arbw-vm-start "$LIMACTL" start arbw-poc
run_safe existing-run-archive archive_existing_run
run_safe runtime-protect-and-stage protect_and_stage_source
run_safe source-deploy deploy_source
run_safe runtime-config-preflight "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/validate_runtime.sh
run_safe wordpress-config-preflight "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/wordpress_preflight.sh

phase "4/8" "Install and verify Python environment"
run_safe python-install "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/install_python.sh
run_safe database-configure "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/configure_from_runtime.sh
run_safe python-tests "$LIMACTL" shell arbw-poc \
  /opt/arbw-poc/.venv/bin/python -m pytest -p no:cacheprovider -q -m 'not repository_only' \
  /opt/arbw-poc/poc/tests
run_safe source-sensitive-scan "$LIMACTL" shell arbw-poc \
  /opt/arbw-poc/.venv/bin/python \
  /opt/arbw-poc/poc/scripts/verify_no_sensitive_evidence.py \
  /tmp/arbw-source-review

phase "5/8" "Verify Lima environment"
CURRENT_COMMAND="lima-current-capture"
"$LIMACTL" list aixiac poc arbw-poc --format=json >"$CURRENT_LIMA_FILE"
test -s "$CURRENT_LIMA_FILE"
cat "$CURRENT_LIMA_FILE"
CURRENT_COMMAND="lima-current-validation"
validate_lima "$CURRENT_LIMA_FILE" Running
CURRENT_COMMAND="luna-host-collection"
PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
  "$REPOSITORY_ROOT/poc/scripts/collect_luna_host.py" \
  --output "$HOST_SNAPSHOT" --poc-baseline "$BASELINE_FILE" \
  --expected-arbw-status Running
run_safe host-snapshot-copy "$LIMACTL" copy "$HOST_SNAPSHOT" \
  arbw-poc:/opt/arbw-poc/host-snapshot.json

phase "6/8" "Run WordPress read-only smoke ($SMOKE_MODE) for one published article"
ARBW_SERVICES_MAY_BE_RUNNING=1
run_safe services-start "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/start_services.sh
ARBW_SMOKE_STARTED=1
run_safe wordpress-real-article-smoke "$LIMACTL" shell arbw-poc bash \
  "/opt/arbw-poc/poc/scripts/$GUEST_SMOKE_SCRIPT" "$TARGET_COMMIT" "$RUN_ID"

phase "7/8" "Collect and verify evidence"
run_safe evidence-verify-guest "$LIMACTL" shell arbw-poc \
  /opt/arbw-poc/.venv/bin/python \
  /opt/arbw-poc/poc/scripts/verify_wordpress_evidence.py \
  --expected-commit "$TARGET_COMMIT" --expected-articles 1 \
  --kind "$EVIDENCE_KIND" "$REMOTE_EVIDENCE_FILE"
run_safe evidence-dir-create mkdir -m 700 -p "$EVIDENCE_DIR"
run_safe evidence-copy "$LIMACTL" copy \
  "arbw-poc:${REMOTE_EVIDENCE_FILE}" "$EVIDENCE_FILE"
run_safe evidence-verify-host env PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
  "$REPOSITORY_ROOT/poc/scripts/verify_wordpress_evidence.py" \
  --expected-commit "$TARGET_COMMIT" --expected-articles 1 \
  --kind "$EVIDENCE_KIND" "$EVIDENCE_FILE"
EVIDENCE_COLLECTED=1
run_safe runtime-unchanged confirm_runtime_unchanged
require_clean_checkout
run_safe git-diff-check git diff --check

phase "8/8" "Cleanup and final VM check"
run_safe services-stop "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/stop_services.sh
ARBW_SERVICES_MAY_BE_RUNNING=0
run_safe arbw-vm-stop "$LIMACTL" stop arbw-poc
ARBW_VM_TOUCHED=0
run_safe lima-list-final "$LIMACTL" list
CURRENT_COMMAND="lima-final-capture"
"$LIMACTL" list aixiac poc arbw-poc --format=json >"$FINAL_LIMA_FILE"
test -s "$FINAL_LIMA_FILE"
cat "$FINAL_LIMA_FILE"
CURRENT_COMMAND="lima-final-validation"
validate_lima "$FINAL_LIMA_FILE" Stopped
CURRENT_COMMAND="evidence-sensitive-scan"
PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
  "$REPOSITORY_ROOT/poc/scripts/verify_no_sensitive_evidence.py" "$EVIDENCE_DIR"
CURRENT_COMMAND="smoke-log-sensitive-scan"
PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
  "$REPOSITORY_ROOT/poc/scripts/verify_no_sensitive_evidence.py" "$LOG_FILE"
FINAL_CHECK_DONE=1
CURRENT_COMMAND="complete"
