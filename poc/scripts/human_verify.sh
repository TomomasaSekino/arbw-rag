#!/usr/bin/env bash
set -Eeuo pipefail

readonly BRANCH="codex/arbw-poc-implementation"
SELF_TEST_MODE=0
VERIFICATION_MODE="human"
REQUESTED_TARGET_COMMIT=""
if [[ "${1:-}" == "--self-test-cleanup" && "${ARBW_HUMAN_VERIFY_SELF_TEST:-}" == "1" ]]; then
  SELF_TEST_MODE=1
  readonly LIMACTL="${ARBW_HUMAN_VERIFY_LIMACTL:?self-test limactl is required}"
elif [[ "${1:-}" == "--machine" && "$#" -eq 2 ]]; then
  VERIFICATION_MODE="machine"
  REQUESTED_TARGET_COMMIT="$2"
  readonly LIMACTL="/opt/local/bin/limactl"
elif [[ "$#" -eq 0 ]]; then
  readonly LIMACTL="/opt/local/bin/limactl"
else
  echo "Usage: $0 [--machine TARGET_COMMIT]" >&2
  exit 2
fi
if [[ "$VERIFICATION_MODE" == "machine" ]]; then
  readonly VERIFICATION_LABEL="LUNA MACHINE VERIFICATION"
  readonly LOG_PREFIX="arbw-luna-machine-verification"
else
  readonly VERIFICATION_LABEL="HUMAN VERIFICATION"
  readonly LOG_PREFIX="arbw-human-verification"
fi
readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
readonly REPOSITORY_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd -P)"
readonly SESSION_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
readonly LOG_FILE="/tmp/${LOG_PREFIX}-${SESSION_ID}.log"
readonly WORK_DIR="$(mktemp -d "/tmp/${LOG_PREFIX}-${SESSION_ID}.XXXXXX")"
readonly BASELINE_FILE="$WORK_DIR/lima-baseline.jsonl"
readonly CURRENT_LIMA_FILE="$WORK_DIR/lima-current.jsonl"
readonly FINAL_LIMA_FILE="$WORK_DIR/lima-final.jsonl"
readonly HOST_SNAPSHOT="$WORK_DIR/host-snapshot.json"
readonly SOURCE_STAGE="$WORK_DIR/source"
readonly SOURCE_ARCHIVE="$WORK_DIR/source.tar"
readonly EVIDENCE_STAGE="$WORK_DIR/evidence"
readonly EXISTING_RUN_STAGE="$WORK_DIR/existing-run"
readonly REMOTE_SOURCE_ARCHIVE="/tmp/arbw-source-${SESSION_ID}.tar"
readonly REMOTE_EXISTING_RUN_ARCHIVE="/tmp/arbw-existing-run-${SESSION_ID}.tar"
readonly REMOTE_RUNTIME_HASH="/tmp/arbw-runtime-${SESSION_ID}.sha256"

CURRENT_PHASE="initialization"
CURRENT_COMMAND="initialize-log"
TARGET_COMMIT="unknown"
ARBW_VM_TOUCHED=0
ARBW_SERVICES_MAY_BE_RUNNING=0
FINAL_CHECK_DONE=0

umask 077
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

generate_environment_evidence() {
  "$LIMACTL" shell arbw-poc bash -s -- "$TARGET_COMMIT" <<'ARBW_GUEST'
set -euo pipefail
target_commit="$1"
set -a
source /opt/arbw-poc/runtime.env
set +a
source /opt/arbw-poc/poc/scripts/runtime_config.sh
effective_config_id="$(arbw_effective_config_id)"
exec /opt/arbw-poc/.venv/bin/python \
  /opt/arbw-poc/poc/scripts/collect_environment.py \
  --output /opt/arbw-poc/run/environment.json \
  --target-git-commit "$target_commit" \
  --config-id "$effective_config_id" \
  --host-snapshot /opt/arbw-poc/host-snapshot.json
ARBW_GUEST
}

cleanup() {
  local original_exit="$?"
  local cleanup_failed=0
  local failure_phase="$CURRENT_PHASE"
  local failure_command="$CURRENT_COMMAND"
  trap - EXIT INT TERM HUP
  set +e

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
    echo "environment.json=$REPOSITORY_ROOT/docs/poc/evidence/environment.json"
    echo "smoke-path.json=$REPOSITORY_ROOT/docs/poc/evidence/smoke-path.json"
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

phase "1/8" "Verify Git head and VM baseline"
run_safe luna-python-present command -v python3
run_safe luna-python-runnable python3 -c \
  'import sys; print(sys.version.split()[0]); raise SystemExit(0)'
run_safe luna-python-version python3 -c \
  'import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] < (3, 15) else 1)'
run_safe luna-python-script-compatibility env PYTHONPATH="$REPOSITORY_ROOT/poc" \
  python3 -c \
  'import runpy, sys; [runpy.run_path(path) for path in sys.argv[1:]]' \
  "$REPOSITORY_ROOT/poc/scripts/collect_luna_host.py" \
  "$REPOSITORY_ROOT/poc/scripts/verify_evidence.py" \
  "$REPOSITORY_ROOT/poc/scripts/verify_no_sensitive_evidence.py"
require_clean_checkout
if [[ "$VERIFICATION_MODE" == "machine" ]]; then
  CURRENT_COMMAND="machine-target-format"
  if [[ ! "$REQUESTED_TARGET_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Machine verification requires a full lowercase commit SHA" >&2
    exit 2
  fi
  LOCAL_HEAD="$(git rev-parse HEAD)"
  TARGET_COMMIT="$LOCAL_HEAD"
  require_equal git-target-head "$TARGET_COMMIT" "$REQUESTED_TARGET_COMMIT"
else
  run_safe git-fetch git fetch origin "$BRANCH"
  require_equal git-branch "$(git branch --show-current)" "$BRANCH"
  LOCAL_HEAD="$(git rev-parse HEAD)"
  REMOTE_HEAD="$(git rev-parse "origin/$BRANCH")"
  TARGET_COMMIT="$REMOTE_HEAD"
  require_equal git-local-remote-head "$LOCAL_HEAD" "$REMOTE_HEAD"
  require_equal git-target-head "$TARGET_COMMIT" "$REMOTE_HEAD"
fi
echo "TARGET_COMMIT=$TARGET_COMMIT"
run_safe lima-list-initial "$LIMACTL" list
CURRENT_COMMAND="lima-baseline-capture"
"$LIMACTL" list aixiac poc arbw-poc --format=json >"$BASELINE_FILE"
test -s "$BASELINE_FILE"
cat "$BASELINE_FILE"
CURRENT_COMMAND="lima-baseline-validation"
validate_lima "$BASELINE_FILE" Stopped
CURRENT_COMMAND="idle"

phase "2/8" "Prepare PR source"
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

phase "3/8" "Protect existing runtime assets"
ARBW_VM_TOUCHED=1
run_safe arbw-vm-start "$LIMACTL" start arbw-poc
run_safe existing-run-archive archive_existing_run
run_safe runtime-protect-and-stage protect_and_stage_source
run_safe source-deploy deploy_source
run_safe runtime-config-preflight "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/validate_runtime.sh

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
run_safe environment-evidence generate_environment_evidence

phase "6/8" "Run synthetic smoke"
ARBW_SERVICES_MAY_BE_RUNNING=1
run_safe services-start "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/start_services.sh
run_safe synthetic-smoke "$LIMACTL" shell arbw-poc bash \
  /opt/arbw-poc/poc/scripts/run_smoke.sh "$TARGET_COMMIT"

phase "7/8" "Collect and verify evidence"
run_safe evidence-verify-guest "$LIMACTL" shell arbw-poc \
  /opt/arbw-poc/.venv/bin/python \
  /opt/arbw-poc/poc/scripts/verify_evidence.py \
  --expected-commit "$TARGET_COMMIT" \
  /opt/arbw-poc/run/environment.json /opt/arbw-poc/run/smoke-path.json
run_safe evidence-stage-create mkdir -m 700 "$EVIDENCE_STAGE"
run_safe environment-copy "$LIMACTL" copy \
  arbw-poc:/opt/arbw-poc/run/environment.json "$EVIDENCE_STAGE/environment.json"
run_safe smoke-copy "$LIMACTL" copy \
  arbw-poc:/opt/arbw-poc/run/smoke-path.json "$EVIDENCE_STAGE/smoke-path.json"
run_safe evidence-verify-host env PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
  "$REPOSITORY_ROOT/poc/scripts/verify_evidence.py" \
  --expected-commit "$TARGET_COMMIT" \
  "$EVIDENCE_STAGE/environment.json" "$EVIDENCE_STAGE/smoke-path.json"
run_safe environment-install install -m 0644 "$EVIDENCE_STAGE/environment.json" \
  "$REPOSITORY_ROOT/docs/poc/evidence/environment.json"
run_safe smoke-install install -m 0644 "$EVIDENCE_STAGE/smoke-path.json" \
  "$REPOSITORY_ROOT/docs/poc/evidence/smoke-path.json"
run_safe repository-sensitive-scan env PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
  "$REPOSITORY_ROOT/poc/scripts/verify_no_sensitive_evidence.py" "$REPOSITORY_ROOT"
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
CURRENT_COMMAND="human-log-sensitive-scan"
PYTHONPATH="$REPOSITORY_ROOT/poc" python3 \
  "$REPOSITORY_ROOT/poc/scripts/verify_no_sensitive_evidence.py" "$LOG_FILE"
FINAL_CHECK_DONE=1
CURRENT_COMMAND="complete"
