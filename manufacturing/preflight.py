"""Offline-only manufacturing preflight; never asserts a live environment is ready.

This checks that the agreed design handoff is present in a checkout and that
synthetic workflow test cases are declared. It does not connect to WordPress,
n8n, PostgreSQL, an Embedding service, Luna or a self-hosted runner.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

REQUIRED_FILES = (
    "docs/design/detailed/ARBW_DetailedDesign_Workflow.xlsx",
    "docs/design/detailed/ARBW_DetailedDesign_Data.xlsx",
    "docs/design/detailed/ARBW_DetailedDesign_Interface.xlsx",
    "docs/design/detailed/ARBW_DetailedDesign_Platform.xlsx",
    "docs/design/detailed/ARBW_DetailedDesign_Traceability.xlsx",
    "docs/implementation/ARBW_ImplementationPlan_v0.1.xlsx",
)
REQUIRED_CASES = frozenset(
    {
        ("WF-SYNC-01", "normal"),
        ("WF-SYNC-01", "duplicate"),
        ("WF-SYNC-01", "rollback"),
        ("WF-SEARCH-01", "normal"),
        ("WF-SEARCH-01", "upstream_unavailable"),
    }
)
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")


class PreflightError(ValueError):
    """A non-sensitive, fixed-message validation failure."""


def validate_catalog(raw: object) -> int:
    if not isinstance(raw, dict) or set(raw) != {"schema_version", "cases"}:
        raise PreflightError("invalid fixture catalog envelope")
    if type(raw["schema_version"]) is not int or raw["schema_version"] != 1:
        raise PreflightError("unsupported fixture catalog version")
    cases = raw["cases"]
    if not isinstance(cases, list) or not cases:
        raise PreflightError("fixture case list is missing")
    seen_ids: set[str] = set()
    present: set[tuple[str, str]] = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"case_id", "workflow", "scenario"}:
            raise PreflightError("invalid fixture case fields")
        case_id, workflow, scenario = (case[k] for k in ("case_id", "workflow", "scenario"))
        if not all(isinstance(v, str) for v in (case_id, workflow, scenario)):
            raise PreflightError("invalid fixture case types")
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,63}", case_id) or case_id in seen_ids:
            raise PreflightError("invalid or duplicate fixture case ID")
        if (workflow, scenario) not in REQUIRED_CASES:
            raise PreflightError("unsupported workflow scenario")
        seen_ids.add(case_id)
        present.add((workflow, scenario))
    if present != REQUIRED_CASES:
        raise PreflightError("required fixture scenarios are missing")
    return len(cases)


def collect_static_checks(repo: Path, catalog: Path) -> dict[str, str | int]:
    if not repo.is_dir():
        raise PreflightError("repository root is unavailable")
    missing = [name for name in REQUIRED_FILES if not (repo / name).is_file()]
    if missing:
        raise PreflightError("required design or plan inputs are missing")
    try:
        raw = json.loads(catalog.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PreflightError("fixture catalog is unreadable") from exc
    count = validate_catalog(raw)
    return {"design_inputs": "present", "fixture_catalog": "valid", "scenario_count": count}


def actual_checkout_commit(repository: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PreflightError("checkout commit cannot be verified") from exc
    actual = result.stdout.strip()
    if result.returncode != 0 or not COMMIT_PATTERN.fullmatch(actual):
        raise PreflightError("checkout commit cannot be verified")
    return actual


def require_clean_checkout(repository: Path) -> None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PreflightError("checkout cleanliness cannot be verified") from exc
    if result.returncode != 0:
        raise PreflightError("checkout cleanliness cannot be verified")
    if result.stdout:
        raise PreflightError("checkout has uncommitted changes")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ARBW manufacturing offline preflight")
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--target-commit", required=True)
    args = parser.parse_args(argv)
    if not COMMIT_PATTERN.fullmatch(args.target_commit):
        print(json.dumps({"status": "failed", "reason": "invalid target commit"}))
        return 2
    try:
        checks = collect_static_checks(args.repository, args.catalog)
        checkout_sha = actual_checkout_commit(args.repository)
        if checkout_sha != args.target_commit:
            raise PreflightError("target commit does not match checkout")
        require_clean_checkout(args.repository)
    except PreflightError as exc:
        # Validation errors intentionally exclude paths, contents and environment values.
        print(json.dumps({"status": "failed", "reason": str(exc)}))
        return 1
    report = {
        "status": "static_preflight_passed",
        "scope": "offline_fixture_only",
        "target_commit": args.target_commit,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
        "live_execution_place": "not_verified",
        "live_input_access": "not_verified",
        "live_output_visibility": "not_verified",
        "live_credentials_and_secrets": "not_verified",
        "live_trigger": "not_verified",
        "live_rerun_and_cleanup": "not_verified",
        "live_batch_execution": "not_verified",
    }
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
