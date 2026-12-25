from pathlib import Path
import os
import re
import shutil
import subprocess

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def test_install_script_recreates_venv_and_enforces_locked_environment() -> None:
    script = (REPOSITORY_ROOT / "poc" / "scripts" / "install_python.sh").read_text(
        encoding="utf-8"
    )
    assert 'rm -rf -- "$venv_path"' in script
    assert "--no-deps --only-binary=:all:" in script
    assert "--no-deps --no-build-isolation --editable" in script
    assert '"$python_bin" -m pip check' in script
    assert "verify_lock.py" in script and "--installed" in script


def test_service_start_uses_unique_log_and_preserves_existing_logs() -> None:
    script = (REPOSITORY_ROOT / "poc" / "scripts" / "start_services.sh").read_text(
        encoding="utf-8"
    )
    assert "$(date -u +%Y%m%dT%H%M%SZ)-$$.log" in script
    assert '>"$run_dir/$name.log"' not in script


def test_database_schema_is_streamed_without_postgres_source_access() -> None:
    script = (
        REPOSITORY_ROOT / "poc" / "scripts" / "configure_database.sh"
    ).read_text(encoding="utf-8")
    assert r"\i /opt/arbw-poc/poc/sql/schema.sql" not in script
    assert "schema_file=/opt/arbw-poc/poc/sql/schema.sql" in script
    assert (
        'sudo -u postgres psql --set ON_ERROR_STOP=1 --dbname arbw_poc '
        '<"$schema_file"'
    ) in script
    assert "ALTER TABLE articles OWNER TO arbw_poc;" in script
    assert "ALTER TABLE chunks OWNER TO arbw_poc;" in script
    assert "chmod" not in script


def runtime_config_environment(config_id: str | None) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            "ARBW_DATABASE_DSN": "postgresql://secret-dsn-marker",
            "ARBW_DB_PASSWORD": "secret-password-marker",
            "ARBW_EMBEDDING_URL": "http://127.0.0.1:11434",
            "ARBW_MODEL_ID": "qwen3-embedding:0.6b",
            "ARBW_EMBEDDING_MODEL_DIGEST": "9999999999999999999999999999999999999999999999999999999999999999",
            "ARBW_EMBEDDING_DIMENSIONS": "1024",
            "ARBW_CHUNK_SIZE": "800",
            "ARBW_CHUNK_OVERLAP": "0",
            "ARBW_SEARCH_LIMIT": "5",
        }
    )
    if config_id is None:
        environment.pop("ARBW_CONFIG_ID", None)
    else:
        environment["ARBW_CONFIG_ID"] = config_id
    return environment


def run_runtime_config(config_id: str | None) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    helper = REPOSITORY_ROOT / "poc" / "scripts" / "runtime_config.sh"
    return subprocess.run(
        [
            BASH,
            "-c",
            'source "$1"; arbw_require_runtime_config; arbw_effective_config_id',
            "runtime-config-test",
            helper.as_posix(),
        ],
        capture_output=True,
        text=True,
        env=runtime_config_environment(config_id),
        check=False,
    )


def test_runtime_config_id_defaults_to_canonical_value() -> None:
    if BASH is None:
        pytest.skip("bash is unavailable in this environment")
    completed = run_runtime_config(None)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "chunk800-overlap0-limit5"


def test_matching_runtime_config_id_is_accepted() -> None:
    if BASH is None:
        pytest.skip("bash is unavailable in this environment")
    completed = run_runtime_config("chunk800-overlap0-limit5")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "chunk800-overlap0-limit5"


def test_mismatched_runtime_config_id_fails_without_logging_secrets() -> None:
    if BASH is None:
        pytest.skip("bash is unavailable in this environment")
    completed = run_runtime_config("stale-config-id")
    assert completed.returncode != 0
    output = completed.stdout + completed.stderr
    assert "ARBW_CONFIG_ID does not match" in output
    assert "secret-dsn-marker" not in output
    assert "secret-password-marker" not in output


def test_runtime_config_validation_does_not_modify_runtime_file(tmp_path: Path) -> None:
    if BASH is None:
        pytest.skip("bash is unavailable in this environment")
    assert BASH is not None
    runtime_file = tmp_path / "runtime.env"
    runtime_file.write_text(
        "\n".join(
            f"{name}={value}"
            for name, value in runtime_config_environment(None).items()
            if name.startswith("ARBW_")
        )
        + "\n",
        encoding="utf-8",
    )
    original = runtime_file.read_bytes()
    helper = REPOSITORY_ROOT / "poc" / "scripts" / "runtime_config.sh"
    completed = subprocess.run(
        [
            BASH,
            "-c",
            'set -a; source "$1"; set +a; source "$2"; '
            "arbw_require_runtime_config; arbw_effective_config_id >/dev/null",
            "runtime-file-test",
            runtime_file.as_posix(),
            helper.as_posix(),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert runtime_file.read_bytes() == original


def test_human_verify_is_fail_fast_and_never_changes_shared_vms() -> None:
    script = (REPOSITORY_ROOT / "poc" / "scripts" / "human_verify.sh").read_text(
        encoding="utf-8"
    )
    assert "set -Eeuo pipefail" in script
    assert "trap cleanup EXIT" in script
    assert '"$LIMACTL" stop arbw-poc' in script
    assert '"$LIMACTL" stop aixiac' not in script
    assert '"$LIMACTL" start aixiac' not in script
    assert '"$LIMACTL" stop poc' not in script
    assert '"$LIMACTL" start poc' not in script
    assert "docs/poc/evidence/history" not in script
    assert 'verify_no_sensitive_evidence.py" "$LOG_FILE"' in script
    assert 'readonly VERIFICATION_LABEL="HUMAN VERIFICATION"' in script
    assert 'echo "$VERIFICATION_LABEL: PASS"' in script
    assert 'echo "$VERIFICATION_LABEL: FAIL"' in script


def test_luna_machine_wrapper_reuses_human_verify_safety_contract() -> None:
    wrapper = (
        REPOSITORY_ROOT / "poc" / "scripts" / "luna_machine_verify.sh"
    ).read_text(encoding="utf-8")
    assert '"${GITHUB_ACTIONS:-}" != "true"' in wrapper
    assert "^[0-9a-f]{40}$" in wrapper
    assert 'exec "$SCRIPT_DIR/human_verify.sh" --machine "$1"' in wrapper
    assert "limactl" not in wrapper

    orchestrator = (
        REPOSITORY_ROOT / "poc" / "scripts" / "human_verify.sh"
    ).read_text(encoding="utf-8")
    assert 'readonly VERIFICATION_LABEL="LUNA MACHINE VERIFICATION"' in orchestrator
    assert 'require_equal git-target-head "$TARGET_COMMIT" "$REQUESTED_TARGET_COMMIT"' in orchestrator
    machine_block = orchestrator.split(
        'if [[ "$VERIFICATION_MODE" == "machine" ]]; then', 2
    )[2].split("else", 1)[0]
    assert "git fetch" not in machine_block


def test_human_verify_checks_host_python_before_touching_vm() -> None:
    script = (REPOSITORY_ROOT / "poc" / "scripts" / "human_verify.sh").read_text(
        encoding="utf-8"
    )
    preflight = script.index("run_safe luna-python-present")
    vm_touch = script.index("ARBW_VM_TOUCHED=1", preflight)
    assert preflight < vm_touch
    assert "run_safe luna-python-runnable" in script[preflight:vm_touch]
    assert "run_safe luna-python-version" in script[preflight:vm_touch]
    assert "(3, 11) <= sys.version_info[:2] < (3, 15)" in script[preflight:vm_touch]
    assert "run_safe luna-python-script-compatibility" in script[preflight:vm_touch]
    assert "collect_luna_host.py" in script[preflight:vm_touch]
    assert "verify_evidence.py" in script[preflight:vm_touch]
    assert "verify_no_sensitive_evidence.py" in script[preflight:vm_touch]
    assert "pip" not in script[preflight:vm_touch]


def test_human_verify_preflights_runtime_before_environment_setup() -> None:
    script = (REPOSITORY_ROOT / "poc" / "scripts" / "human_verify.sh").read_text(
        encoding="utf-8"
    )
    preflight = script.index("run_safe runtime-config-preflight")
    assert script.index("run_safe source-deploy") < preflight
    assert preflight < script.index("run_safe python-install")
    assert preflight < script.index("run_safe environment-evidence")
    assert "validate_runtime.sh" in script[preflight : script.index('phase "4/8"')]


def test_runtime_preflight_requires_keys_without_printing_values() -> None:
    helper = (REPOSITORY_ROOT / "poc" / "scripts" / "runtime_config.sh").read_text(
        encoding="utf-8"
    )
    for name in (
        "ARBW_DATABASE_DSN",
        "ARBW_DB_PASSWORD",
        "ARBW_EMBEDDING_URL",
        "ARBW_MODEL_ID",
        "ARBW_EMBEDDING_MODEL_DIGEST",
        "ARBW_EMBEDDING_DIMENSIONS",
        "ARBW_CHUNK_SIZE",
        "ARBW_CHUNK_OVERLAP",
        "ARBW_SEARCH_LIMIT",
    ):
        assert name in helper
    required_block = helper.split("local required=(", 1)[1].split(")", 1)[0]
    assert "ARBW_CONFIG_ID" not in required_block
    validator = (
        REPOSITORY_ROOT / "poc" / "scripts" / "validate_runtime.sh"
    ).read_text(encoding="utf-8")
    assert "values redacted" in validator
    assert 'cat "$runtime_file"' not in validator


def wordpress_smoke_script() -> str:
    return (
        REPOSITORY_ROOT / "poc" / "scripts" / "wordpress_real_article_smoke.sh"
    ).read_text(encoding="utf-8")


def test_wordpress_smoke_is_fail_fast_and_never_changes_shared_vms() -> None:
    script = wordpress_smoke_script()
    assert "set -Eeuo pipefail" in script
    assert "trap cleanup EXIT" in script
    assert '"$LIMACTL" stop arbw-poc' in script
    assert '"$LIMACTL" stop aixiac' not in script
    assert '"$LIMACTL" start aixiac' not in script
    assert '"$LIMACTL" stop poc' not in script
    assert '"$LIMACTL" start poc' not in script
    assert 'readonly VERIFICATION_LABEL="WORDPRESS REAL ARTICLE SMOKE"' in script
    assert 'echo "$VERIFICATION_LABEL: PASS"' in script
    assert 'echo "$VERIFICATION_LABEL: FAIL"' in script
    assert '"${GITHUB_ACTIONS:-}" != "true"' in script
    assert "^[0-9a-f]{40}$" in script


def test_wordpress_smoke_checks_host_python_before_touching_vm() -> None:
    script = wordpress_smoke_script()
    preflight = script.index("run_safe luna-python-present")
    vm_touch = script.index("ARBW_VM_TOUCHED=1", preflight)
    assert preflight < vm_touch
    assert "run_safe luna-python-version" in script[preflight:vm_touch]
    assert "(3, 11) <= sys.version_info[:2] < (3, 15)" in script[preflight:vm_touch]
    assert "verify_wordpress_evidence.py" in script[preflight:vm_touch]
    assert "verify_no_sensitive_evidence.py" in script[preflight:vm_touch]
    assert 'require_equal git-target-head "$TARGET_COMMIT" "$REQUESTED_TARGET_COMMIT"' in script
    assert "git fetch" not in script


def test_wordpress_smoke_preflights_runtime_and_wordpress_before_real_access() -> None:
    script = wordpress_smoke_script()
    runtime_preflight = script.index("run_safe runtime-config-preflight")
    wordpress_preflight = script.index("run_safe wordpress-config-preflight")
    smoke = script.index("run_safe wordpress-real-article-smoke")
    assert script.index("run_safe source-deploy") < runtime_preflight
    assert runtime_preflight < wordpress_preflight < smoke
    assert "validate_runtime.sh" in script[runtime_preflight:wordpress_preflight]
    assert "wordpress_preflight.sh" in script[wordpress_preflight:smoke]
    assert script.index("run_safe services-start") < smoke


def test_wordpress_smoke_protects_runtime_and_keeps_evidence_off_git() -> None:
    script = wordpress_smoke_script()
    assert "sha256sum /opt/arbw-poc/runtime.env" in script
    assert 'sha256sum --check "$runtime_hash"' in script
    assert "run_safe runtime-unchanged confirm_runtime_unchanged" in script
    assert "docs/poc/evidence" not in script
    assert "git add" not in script
    assert "git commit" not in script
    assert "git push" not in script
    assert 'EVIDENCE_DIR="$EVIDENCE_ROOT/$RUN_ID"' in script
    assert 'verify_no_sensitive_evidence.py" "$EVIDENCE_DIR"' in script
    assert 'verify_no_sensitive_evidence.py" "$LOG_FILE"' in script


def test_wordpress_smoke_stays_read_only_and_skips_query_evaluation() -> None:
    script = wordpress_smoke_script()
    assert "run_smoke.sh" not in script
    assert "evaluate" not in script
    assert "--limit 1" not in script
    guest = (
        REPOSITORY_ROOT / "poc" / "scripts" / "run_wordpress_smoke.sh"
    ).read_text(encoding="utf-8")
    assert "-m arbw_poc.ingest" in guest
    assert "--limit 1" in guest
    assert '"$(hostname)" != "lima-arbw-poc"' in guest
    assert "smoke_path.py" not in guest
    assert "evaluate" not in guest
    assert 'cat "$runtime_file"' not in guest


def test_wordpress_preflight_reports_presence_without_printing_values() -> None:
    preflight = (
        REPOSITORY_ROOT / "poc" / "scripts" / "wordpress_preflight.sh"
    ).read_text(encoding="utf-8")
    assert '"$(hostname)" != "lima-arbw-poc"' in preflight
    assert "arbw_require_runtime_config" in preflight
    assert 'echo "ARBW_WORDPRESS_BASE_URL=configured"' in preflight
    assert 'echo "ARBW_WORDPRESS_CREDENTIALS=configured"' in preflight
    assert 'echo "ARBW_WORDPRESS_CREDENTIALS=not configured"' in preflight
    assert "values redacted" in preflight
    for leak in (
        'echo "$ARBW_WORDPRESS_BASE_URL"',
        "$ARBW_WORDPRESS_USERNAME\"",
        "$ARBW_WORDPRESS_APP_" + "PASSWORD\"",
        'cat "$runtime_file"',
    ):
        assert leak not in preflight
    assert "https://*" in preflight


def test_synthetic_smoke_contract_is_not_changed_by_wordpress_smoke() -> None:
    orchestrator = (
        REPOSITORY_ROOT / "poc" / "scripts" / "human_verify.sh"
    ).read_text(encoding="utf-8")
    assert "wordpress" not in orchestrator.lower()
    assert 'run_safe synthetic-smoke "$LIMACTL" shell arbw-poc bash' in orchestrator
    assert "run_smoke.sh" in orchestrator
    run_smoke = (REPOSITORY_ROOT / "poc" / "scripts" / "run_smoke.sh").read_text(
        encoding="utf-8"
    )
    assert "smoke_path.py" in run_smoke
    assert "wordpress" not in run_smoke.lower()


def find_usable_bash() -> str | None:
    candidates = [shutil.which("bash")]
    if os.name == "nt":
        candidates.append(r"C:\Program Files\Git\bin\bash.exe")
    for candidate in candidates:
        if candidate is None or not Path(candidate).is_file():
            continue
        try:
            completed = subprocess.run(
                [candidate, "-c", "true"], capture_output=True, timeout=5, check=False
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if completed.returncode == 0:
            return candidate
    return None


BASH = find_usable_bash()


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_all_shell_scripts_pass_bash_syntax_check() -> None:
    assert BASH is not None
    scripts = sorted((REPOSITORY_ROOT / "poc" / "scripts").glob("*.sh"))
    completed = subprocess.run(
        [BASH, "-n", *map(str, scripts)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_human_verify_failure_runs_arbw_only_cleanup(tmp_path: Path) -> None:
    assert BASH is not None
    calls = tmp_path / "limactl-calls.txt"
    mock_limactl = tmp_path / "limactl"
    mock_limactl.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>"$ARBW_MOCK_CALLS"\n',
        encoding="utf-8",
    )
    mock_limactl.chmod(0o755)
    environment = os.environ.copy()
    environment.update(
        {
            "ARBW_HUMAN_VERIFY_SELF_TEST": "1",
            "ARBW_HUMAN_VERIFY_LIMACTL": str(mock_limactl),
            "ARBW_MOCK_CALLS": str(calls),
        }
    )
    script = REPOSITORY_ROOT / "poc" / "scripts" / "human_verify.sh"
    completed = subprocess.run(
        [BASH, str(script), "--self-test-cleanup"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert completed.returncode != 0
    assert "HUMAN VERIFICATION: FAIL" in completed.stdout
    assert "PHASE=self-test-cleanup" in completed.stdout
    assert "COMMAND=injected-failure" in completed.stdout
    recorded = calls.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("shell arbw-poc ") for line in recorded)
    assert "stop arbw-poc" in recorded
    assert not any(re.search(r"^(?:start|stop) (?:aixiac|poc)$", line) for line in recorded)


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_smoke_failure_runs_arbw_only_cleanup(tmp_path: Path) -> None:
    assert BASH is not None
    calls = tmp_path / "limactl-calls.txt"
    mock_limactl = tmp_path / "limactl"
    mock_limactl.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>"$ARBW_MOCK_CALLS"\n',
        encoding="utf-8",
    )
    mock_limactl.chmod(0o755)
    environment = os.environ.copy()
    environment.update(
        {
            "ARBW_WORDPRESS_SMOKE_SELF_TEST": "1",
            "ARBW_WORDPRESS_SMOKE_LIMACTL": str(mock_limactl),
            "ARBW_WORDPRESS_SMOKE_EVIDENCE_ROOT": str(tmp_path / "evidence"),
            "ARBW_MOCK_CALLS": str(calls),
        }
    )
    environment.pop("GITHUB_ACTIONS", None)
    script = REPOSITORY_ROOT / "poc" / "scripts" / "wordpress_real_article_smoke.sh"
    completed = subprocess.run(
        [BASH, str(script), "--self-test-cleanup"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert completed.returncode != 0
    assert "WORDPRESS REAL ARTICLE SMOKE: FAIL" in completed.stdout
    assert "PHASE=self-test-cleanup" in completed.stdout
    assert "COMMAND=injected-failure" in completed.stdout
    recorded = calls.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("shell arbw-poc ") for line in recorded)
    assert "stop arbw-poc" in recorded
    assert not any(re.search(r"^(?:start|stop) (?:aixiac|poc)$", line) for line in recorded)


GUEST_ROOT = "/opt/arbw-poc"
GUEST_HOSTNAME = "lima-arbw-poc"
UNEXPECTED_HOSTNAME = "not-the-arbw-poc-vm"
WORDPRESS_SECRET_MARKERS = {
    "base_url": "https://wordpress.invalid-secret-marker",
    "username": "username-secret-marker",
    "app_password": "app-password-secret-marker",
}


def stage_wordpress_preflight(tmp_path: Path, wordpress: dict[str, str]) -> Path:
    """Copy the guest preflight into tmp_path with its fixed guest root rebound."""
    guest = tmp_path / "guest"
    (guest / "poc" / "scripts").mkdir(parents=True)
    helper = REPOSITORY_ROOT / "poc" / "scripts" / "runtime_config.sh"
    shutil.copyfile(helper, guest / "poc" / "scripts" / "runtime_config.sh")
    lines = [
        f"{name}={value}"
        for name, value in runtime_config_environment(None).items()
        if name.startswith("ARBW_")
    ]
    lines += [f"ARBW_WORDPRESS_{name.upper()}={value}" for name, value in wordpress.items()]
    (guest / "runtime.env").write_text("\n".join(lines) + "\n", encoding="utf-8")
    script = tmp_path / "wordpress_preflight.sh"
    original = (
        REPOSITORY_ROOT / "poc" / "scripts" / "wordpress_preflight.sh"
    ).read_text(encoding="utf-8")
    script.write_text(original.replace(GUEST_ROOT, guest.as_posix()), encoding="utf-8")
    return script


def run_wordpress_preflight(
    tmp_path: Path, wordpress: dict[str, str], on_guest: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run the guest preflight with the host identity always stubbed.

    Both cases must stub `hostname`: this suite also runs inside the arbw-poc
    VM, where the real host identity genuinely is GUEST_HOSTNAME, so relying on
    the ambient hostname would make the guard test pass on a normal PC and fail
    in the VM.
    """
    assert BASH is not None
    script = stage_wordpress_preflight(tmp_path, wordpress)
    hostname = GUEST_HOSTNAME if on_guest else UNEXPECTED_HOSTNAME
    prelude = f"hostname() {{ echo {hostname}; }}; "
    return subprocess.run(
        [BASH, "-c", f'{prelude}. "$1"', "wordpress-preflight-test", script.as_posix()],
        capture_output=True,
        text=True,
        check=False,
    )


def assert_no_wordpress_values_leaked(completed: subprocess.CompletedProcess[str]) -> None:
    output = completed.stdout + completed.stderr
    for marker in WORDPRESS_SECRET_MARKERS.values():
        assert marker not in output
    assert "secret-dsn-marker" not in output
    assert "secret-password-marker" not in output


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_preflight_accepts_base_url_without_credentials(tmp_path: Path) -> None:
    completed = run_wordpress_preflight(
        tmp_path, {"base_url": WORDPRESS_SECRET_MARKERS["base_url"]}
    )
    assert completed.returncode == 0, completed.stderr
    assert "ARBW_WORDPRESS_BASE_URL=configured" in completed.stdout
    assert "ARBW_WORDPRESS_CREDENTIALS=not configured" in completed.stdout
    assert "values redacted" in completed.stdout
    assert_no_wordpress_values_leaked(completed)


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_preflight_accepts_complete_credentials(tmp_path: Path) -> None:
    completed = run_wordpress_preflight(tmp_path, dict(WORDPRESS_SECRET_MARKERS))
    assert completed.returncode == 0, completed.stderr
    assert "ARBW_WORDPRESS_CREDENTIALS=configured" in completed.stdout
    assert_no_wordpress_values_leaked(completed)


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_preflight_rejects_partial_credentials(tmp_path: Path) -> None:
    completed = run_wordpress_preflight(
        tmp_path,
        {
            "base_url": WORDPRESS_SECRET_MARKERS["base_url"],
            "username": WORDPRESS_SECRET_MARKERS["username"],
        },
    )
    assert completed.returncode != 0
    assert "partially configured" in completed.stderr
    assert_no_wordpress_values_leaked(completed)


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_preflight_rejects_missing_or_plaintext_base_url(tmp_path: Path) -> None:
    missing = run_wordpress_preflight(tmp_path / "missing", {})
    assert missing.returncode != 0
    assert "ARBW_WORDPRESS_BASE_URL is not set" in missing.stderr
    assert_no_wordpress_values_leaked(missing)

    plaintext = run_wordpress_preflight(
        tmp_path / "plaintext", {"base_url": "http://wordpress.invalid-secret-marker"}
    )
    assert plaintext.returncode != 0
    assert "must use https" in plaintext.stderr
    assert "wordpress.invalid-secret-marker" not in plaintext.stdout + plaintext.stderr


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_preflight_refuses_unexpected_host(tmp_path: Path) -> None:
    completed = run_wordpress_preflight(
        tmp_path, {"base_url": WORDPRESS_SECRET_MARKERS["base_url"]}, on_guest=False
    )
    assert completed.returncode != 0
    # The stubbed identity must be the one the guard rejected, so this result is
    # identical on a normal PC and inside the arbw-poc VM.
    assert f"unexpected host: {UNEXPECTED_HOSTNAME}" in completed.stderr
    assert "ARBW_WORDPRESS_BASE_URL=configured" not in completed.stdout
    assert_no_wordpress_values_leaked(completed)


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_preflight_still_requires_core_runtime_configuration(
    tmp_path: Path,
) -> None:
    script = stage_wordpress_preflight(
        tmp_path, {"base_url": WORDPRESS_SECRET_MARKERS["base_url"]}
    )
    runtime_file = tmp_path / "guest" / "runtime.env"
    runtime_file.write_text(
        "\n".join(
            line
            for line in runtime_file.read_text(encoding="utf-8").splitlines()
            if not line.startswith("ARBW_DATABASE_DSN=")
        )
        + "\n",
        encoding="utf-8",
    )
    assert BASH is not None
    completed = subprocess.run(
        [
            BASH,
            "-c",
            'hostname() { echo lima-arbw-poc; }; . "$1"',
            "wordpress-preflight-test",
            script.as_posix(),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode != 0
    assert "Missing required runtime configuration: ARBW_DATABASE_DSN" in completed.stderr
    assert "ARBW_WORDPRESS_BASE_URL=configured" not in completed.stdout


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
def test_wordpress_smoke_refuses_manual_invocation_outside_actions() -> None:
    assert BASH is not None
    environment = os.environ.copy()
    environment.pop("GITHUB_ACTIONS", None)
    environment.pop("ARBW_WORDPRESS_SMOKE_SELF_TEST", None)
    script = REPOSITORY_ROOT / "poc" / "scripts" / "wordpress_real_article_smoke.sh"
    completed = subprocess.run(
        [BASH, str(script), "0" * 40],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert completed.returncode == 2
    assert "must be started by GitHub Actions" in completed.stderr

    rejected = subprocess.run(
        [BASH, str(script), "not-a-commit"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert rejected.returncode == 2
    assert "Usage:" in rejected.stderr


def test_minimal_smoke_guest_script_embeds_one_chunk_without_db_writes() -> None:
    guest = (
        REPOSITORY_ROOT / "poc" / "scripts" / "run_minimal_smoke.sh"
    ).read_text(encoding="utf-8")
    assert '"$(hostname)" != "lima-arbw-poc"' in guest
    assert "-m arbw_poc.minimal_smoke" in guest
    assert "minimal-$run_id.json" in guest
    # The diagnostic must not reuse the full ingest entry point.
    assert "arbw_poc.ingest" not in guest
    assert "--limit" not in guest
    assert 'cat "$runtime_file"' not in guest


def test_orchestrator_selects_the_smoke_mode_without_changing_ingest() -> None:
    script = wordpress_smoke_script()
    assert 'SMOKE_MODE="${2:-minimal}"' in script
    assert 'GUEST_SMOKE_SCRIPT="run_minimal_smoke.sh"' in script
    assert 'GUEST_SMOKE_SCRIPT="run_wordpress_smoke.sh"' in script
    assert 'EVIDENCE_KIND="minimal"' in script
    assert 'EVIDENCE_KIND="ingest"' in script
    assert '--kind "$EVIDENCE_KIND"' in script
    # Existing safety contract is unchanged.
    assert '"$LIMACTL" stop aixiac' not in script
    assert '"$LIMACTL" start poc' not in script


def test_minimal_smoke_module_is_separate_from_production_ingest() -> None:
    ingest = (REPOSITORY_ROOT / "poc" / "arbw_poc" / "ingest.py").read_text(encoding="utf-8")
    minimal = (
        REPOSITORY_ROOT / "poc" / "arbw_poc" / "minimal_smoke.py"
    ).read_text(encoding="utf-8")
    # The production ingest path must not know about the diagnostic.
    assert "minimal_smoke" not in ingest
    assert "minimal smoke" not in ingest.lower()
    # The diagnostic never writes to the repository.
    assert "Repository(" not in minimal
    assert "replace_article" not in minimal


def smoke_invocation(script: str) -> str:
    """The Phase 6 guest command, including its line continuation."""
    start = script.index("run_safe wordpress-real-article-smoke")
    return script[start : script.index("\n\n", start)]


def test_phase_six_runs_the_guest_script_chosen_by_the_smoke_mode() -> None:
    invocation = smoke_invocation(wordpress_smoke_script())
    # Quoted so the guest path cannot word-split.
    assert '"/opt/arbw-poc/poc/scripts/$GUEST_SMOKE_SCRIPT"' in invocation
    # A hardcoded guest path here silently runs full ingest in minimal mode.
    assert "run_wordpress_smoke.sh" not in invocation
    assert "run_minimal_smoke.sh" not in invocation
    assert '"$TARGET_COMMIT" "$RUN_ID"' in invocation


def mode_selection_block(script: str) -> str:
    start = script.index('if [[ "$SMOKE_MODE" == "minimal" ]]; then')
    return script[start : script.index("\nreadonly SMOKE_MODE", start)]


@pytest.mark.skipif(BASH is None, reason="bash is unavailable in this environment")
@pytest.mark.parametrize(
    ("mode", "guest_script", "kind", "remote_name"),
    [
        ("minimal", "run_minimal_smoke.sh", "minimal", "minimal-run1.json"),
        ("search", "run_search_smoke.sh", "search", "search-run1.json"),
        ("phase2", "run_phase2_measurement.sh", "phase2", "phase2-run1.json"),
        ("migrate", "run_migration_batch.sh", "migration", "migration-run1.json"),
        ("full", "run_wordpress_smoke.sh", "ingest", "ingest-run1.json"),
    ],
)
def test_mode_selection_resolves_the_guest_script_and_evidence(
    mode: str, guest_script: str, kind: str, remote_name: str
) -> None:
    """Executes the real branch so a mode/guest-script mismatch cannot pass."""
    assert BASH is not None
    program = "\n".join(
        [
            'SMOKE_MODE="$1"',
            "RUN_ID=run1",
            "EVIDENCE_DIR=/tmp/evidence",
            mode_selection_block(wordpress_smoke_script()),
            'echo "$GUEST_SMOKE_SCRIPT|$EVIDENCE_KIND|$EVIDENCE_FILE|$REMOTE_EVIDENCE_FILE"',
        ]
    )
    completed = subprocess.run(
        [BASH, "-c", program, "mode-selection-test", mode],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    resolved = completed.stdout.strip().split("|")
    assert resolved[0] == guest_script
    assert resolved[1] == kind
    assert resolved[2].endswith(f"{kind}.json")
    assert resolved[3].endswith(remote_name)


def test_mode_selected_variables_are_referenced_not_only_assigned() -> None:
    script = wordpress_smoke_script()
    for name in ("GUEST_SMOKE_SCRIPT", "EVIDENCE_KIND", "REMOTE_EVIDENCE_FILE", "EVIDENCE_FILE"):
        assert script.count(f"readonly {name}=") == 5, name
        assert script.count(f"${name}") >= 1, f"{name} is assigned but never used"


def test_search_smoke_guest_script_reads_only() -> None:
    guest = (
        REPOSITORY_ROOT / "poc" / "scripts" / "run_search_smoke.sh"
    ).read_text(encoding="utf-8")
    assert '"$(hostname)" != "lima-arbw-poc"' in guest
    assert "-m arbw_poc.search_smoke" in guest
    assert "search-$run_id.json" in guest
    assert "arbw_poc.ingest" not in guest
    assert "arbw_poc.minimal_smoke" not in guest
    assert 'cat "$runtime_file"' not in guest


def test_orchestrator_supports_the_search_smoke_mode() -> None:
    script = wordpress_smoke_script()
    assert 'GUEST_SMOKE_SCRIPT="run_search_smoke.sh"' in script
    assert 'EVIDENCE_KIND="search"' in script
    assert '"$SMOKE_MODE" == "search"' in script


def test_phase2_guest_script_measures_every_candidate() -> None:
    guest = (
        REPOSITORY_ROOT / "poc" / "scripts" / "run_phase2_measurement.sh"
    ).read_text(encoding="utf-8")
    assert '"$(hostname)" != "lima-arbw-poc"' in guest
    assert "-m arbw_poc.phase2_runner" in guest
    assert "phase2-$run_id.json" in guest
    assert "--gold-scaffold" in guest
    assert 'cat "$runtime_file"' not in guest
    # The gold scaffold stays on Luna, never in the collected evidence file.
    assert "gold-scaffold-$run_id.json" in guest


def test_orchestrator_supports_the_phase2_mode() -> None:
    script = wordpress_smoke_script()
    assert 'GUEST_SMOKE_SCRIPT="run_phase2_measurement.sh"' in script
    assert 'EVIDENCE_KIND="phase2"' in script
    assert '"$SMOKE_MODE" == "phase2"' in script


def test_migration_guest_script_runs_the_ordered_batch() -> None:
    guest = (
        REPOSITORY_ROOT / "poc" / "scripts" / "run_migration_batch.sh"
    ).read_text(encoding="utf-8")
    assert '"$(hostname)" != "lima-arbw-poc"' in guest
    assert "-m arbw_poc.migration_batch" in guest
    assert "migration-$run_id.json" in guest
    assert 'cat "$runtime_file"' not in guest
    # The batch is a single command, so nothing else can interleave.
    assert "arbw_poc.ingest" not in guest
    assert "arbw_poc.search_smoke" not in guest
    assert "arbw_poc.phase2_runner" not in guest


def test_orchestrator_supports_the_migration_mode() -> None:
    script = wordpress_smoke_script()
    assert 'GUEST_SMOKE_SCRIPT="run_migration_batch.sh"' in script
    assert 'EVIDENCE_KIND="migration"' in script
    assert '"$SMOKE_MODE" == "migrate"' in script


def test_local_embedding_service_is_no_longer_started() -> None:
    start = (REPOSITORY_ROOT / "poc" / "scripts" / "start_services.sh").read_text(
        encoding="utf-8"
    )
    stop = (REPOSITORY_ROOT / "poc" / "scripts" / "stop_services.sh").read_text(
        encoding="utf-8"
    )
    for script in (start, stop):
        assert "embedding_service" not in script
        assert "18081" not in script
    assert "arbw_poc.app:app" in start
    assert "for name in arbw; do" in stop


def test_runtime_configuration_requires_the_pinned_digest() -> None:
    helper = (REPOSITORY_ROOT / "poc" / "scripts" / "runtime_config.sh").read_text(
        encoding="utf-8"
    )
    required = helper.split("local required=(", 1)[1].split(")", 1)[0]
    assert "ARBW_EMBEDDING_MODEL_DIGEST" in required
    assert "ARBW_MODEL_REVISION" not in required


def database_schema() -> str:
    return (REPOSITORY_ROOT / "poc" / "sql" / "schema.sql").read_text(encoding="utf-8")


def test_schema_widens_the_revision_column_without_deleting_vectors() -> None:
    """schema.sql runs before the Ollama preflight, so it may not destroy data.

    The orchestrator applies the schema in phase 4 and only reaches the guest
    batch, and therefore the preflight, in phase 6. A DELETE here would drop the
    existing index before anything had confirmed that kuro-pc is reachable, the
    model is present and the digest matches.
    """
    schema = database_schema()
    assert "ALTER TABLE chunks ALTER COLUMN model_revision TYPE char(64);" in schema
    upper = schema.upper()
    for destructive in ("DELETE FROM", "TRUNCATE", "DROP TABLE", "DROP INDEX"):
        assert destructive not in upper, destructive


def test_schema_is_applied_before_the_preflight_and_leaves_the_index_intact() -> None:
    """Pins the real orchestrator order: schema change -> preflight -> index change."""
    script = wordpress_smoke_script()
    schema_step = script.index("poc/scripts/configure_from_runtime.sh")
    batch_step = script.index('"/opt/arbw-poc/poc/scripts/$GUEST_SMOKE_SCRIPT"')
    assert schema_step < batch_step
    # The only step between them that touches the database is the schema, and the
    # schema is non-destructive, so nothing removes a vector before the preflight.
    between = script[schema_step:batch_step].upper()
    for destructive in ("DELETE FROM", "TRUNCATE", "DROP TABLE"):
        assert destructive not in between, destructive
    assert "DELETE FROM" not in database_schema().upper()


def test_the_preflight_is_the_first_thing_the_migration_batch_does() -> None:
    """The guest batch is one command, and its first step is the preflight."""
    from arbw_poc import migration_batch

    assert migration_batch.STEP_ORDER[0] == "preflight"
    assert migration_batch.STEP_ORDER[1] == "reindex"
    guest = (
        REPOSITORY_ROOT / "poc" / "scripts" / "run_migration_batch.sh"
    ).read_text(encoding="utf-8")
    assert "psql" not in guest
    assert "schema.sql" not in guest
