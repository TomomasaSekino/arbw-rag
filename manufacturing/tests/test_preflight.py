"""Regression tests for the offline manufacturing preflight contract."""

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "manufacturing" / "preflight.py"
CATALOG = ROOT / "manufacturing" / "fixtures" / "cases.json"
COMMIT = subprocess.run(
    ["git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD"],
    capture_output=True,
    text=True,
    check=True,
).stdout.strip()


def run_preflight(repo: Path, catalog: Path, commit: str = COMMIT):
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repository",
            str(repo),
            "--catalog",
            str(catalog),
            "--target-commit",
            commit,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_repository_fixture_preflight_has_no_live_approval_claim():
    result = run_preflight(ROOT, CATALOG)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "static_preflight_passed"
    assert report["scope"] == "offline_fixture_only"
    assert report["checks"]["scenario_count"] == 5
    assert report["target_commit"] == COMMIT
    assert all(
        report[field] == "not_verified"
        for field in (
            "live_execution_place",
            "live_input_access",
            "live_output_visibility",
            "live_credentials_and_secrets",
            "live_trigger",
            "live_rerun_and_cleanup",
            "live_batch_execution",
        )
    )


def test_catalog_rejects_unexpected_fields_without_echoing_sensitive_text(tmp_path):
    payload = json.loads(CATALOG.read_text(encoding="utf-8"))
    payload["secret_value"] = "fixture-secret-marker"
    catalog = tmp_path / "cases.json"
    catalog.write_text(json.dumps(payload), encoding="utf-8")
    result = run_preflight(ROOT, catalog)
    assert result.returncode == 1
    assert "invalid fixture catalog envelope" in result.stdout
    assert "fixture-secret-marker" not in result.stdout + result.stderr


def test_catalog_requires_all_workflow_scenarios(tmp_path):
    payload = json.loads(CATALOG.read_text(encoding="utf-8"))
    payload["cases"] = payload["cases"][:-1]
    catalog = tmp_path / "cases.json"
    catalog.write_text(json.dumps(payload), encoding="utf-8")
    result = run_preflight(ROOT, catalog)
    assert result.returncode == 1
    assert "required fixture scenarios are missing" in result.stdout


def test_catalog_rejects_duplicate_identifiers(tmp_path):
    payload = json.loads(CATALOG.read_text(encoding="utf-8"))
    payload["cases"][1]["case_id"] = payload["cases"][0]["case_id"]
    catalog = tmp_path / "cases.json"
    catalog.write_text(json.dumps(payload), encoding="utf-8")
    result = run_preflight(ROOT, catalog)
    assert result.returncode == 1
    assert "duplicate fixture case ID" in result.stdout


def test_missing_design_input_does_not_claim_readiness(tmp_path):
    result = run_preflight(tmp_path, CATALOG)
    assert result.returncode == 1
    assert "required design or plan inputs are missing" in result.stdout


def test_commit_must_be_full_sha():
    result = run_preflight(ROOT, CATALOG, "main")
    assert result.returncode == 2
    assert "invalid target commit" in result.stdout


def test_mismatched_commit_is_rejected_without_pass_evidence():
    incorrect = "0" * 40 if COMMIT != "0" * 40 else "1" * 40
    result = run_preflight(ROOT, CATALOG, incorrect)
    assert result.returncode == 1
    assert "target commit does not match checkout" in result.stdout
    assert "static_preflight_passed" not in result.stdout


def test_uncommitted_or_untracked_checkout_changes_are_rejected(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    required = (
        "docs/design/detailed/ARBW_DetailedDesign_Workflow.xlsx",
        "docs/design/detailed/ARBW_DetailedDesign_Data.xlsx",
        "docs/design/detailed/ARBW_DetailedDesign_Interface.xlsx",
        "docs/design/detailed/ARBW_DetailedDesign_Platform.xlsx",
        "docs/design/detailed/ARBW_DetailedDesign_Traceability.xlsx",
        "docs/implementation/ARBW_ImplementationPlan_v0.1.xlsx",
    )
    for name in required:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture", encoding="utf-8")
    tracked = repo / "docs/design/detailed/README.md"
    tracked.write_text("baseline\\n", encoding="utf-8")

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, check=True,
        ).stdout.strip()

    git("init", "--quiet")
    git("add", ".")
    git("-c", "user.name=Fixture Test", "-c", "user.email=fixture@example.invalid",
        "commit", "--quiet", "-m", "baseline")
    commit = git("rev-parse", "HEAD")

    clean = run_preflight(repo, CATALOG, commit)
    assert clean.returncode == 0, clean.stdout + clean.stderr

    tracked.write_text("modified\\n", encoding="utf-8")
    dirty = run_preflight(repo, CATALOG, commit)
    assert dirty.returncode == 1
    assert "checkout has uncommitted changes" in dirty.stdout
    assert "static_preflight_passed" not in dirty.stdout
    assert "README.md" not in dirty.stdout + dirty.stderr

    tracked.write_text("baseline\\n", encoding="utf-8")
    (repo / "untracked-note.txt").write_text("local", encoding="utf-8")
    untracked = run_preflight(repo, CATALOG, commit)
    assert untracked.returncode == 1
    assert "checkout has uncommitted changes" in untracked.stdout
    assert "untracked-note.txt" not in untracked.stdout + untracked.stderr
