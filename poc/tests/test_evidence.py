import json
from pathlib import Path
import importlib.util

import pytest

COMMIT = "a" * 40
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "verify_evidence", REPOSITORY_ROOT / "poc" / "scripts" / "verify_evidence.py"
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
validate_evidence = MODULE.validate_evidence
ENVIRONMENT_REQUIRED_PATHS = MODULE.ENVIRONMENT_REQUIRED_PATHS


def valid_payload() -> dict:
    return {
        "evidence_type": "smoke",
        "run_id": "run-1",
        "target_git_commit": COMMIT,
        "config_id": "config-1",
        "captured_at": "2026-09-04T00:00:00+00:00",
        "execution_command": "command",
        "exit_code": 0,
        "vm_state": {
            "aixiac": "stopped",
            "arbw-poc": "running",
            "poc": "running_unchanged",
        },
        "asfnps_poc_comparison": {
            "unchanged": True,
            "baseline_sha256": "c" * 64,
            "current_sha256": "c" * 64,
        },
    }


def valid_environment_payload() -> dict:
    payload = valid_payload()
    payload.update(
        {
            "evidence_type": "environment",
            "host_measurement_captured_at": "2026-09-04T00:00:00+00:00",
            "lima_version": "2.2.0",
            "luna_host_os": {
                "product_name": "macOS",
                "product_version": "12.7.6",
                "build_version": "21H1320",
            },
            "host_resources": {
                "cpu": {"logical_count": 4, "usage": "CPU usage: measured", "load_average_1m": 1.0},
                "memory": {"total_bytes": 16_000_000_000, "available_bytes": 8_000_000_000},
            },
            "lima_vm": {
                "name": "arbw-poc",
                "vcpus": 2,
                "memory_bytes": 4_294_967_296,
                "disk_bytes": 42_949_672_960,
                "guest_os": "Ubuntu 26.04",
            },
            "python": {"version": "3.14.4"},
            "postgresql": {"version": "18.6"},
            "pgvector": {"version": "0.8.1"},
            "model": {
                "model_id": "qwen3-embedding:0.6b",
                "model_revision": "9999999999999999999999999999999999999999999999999999999999999999",
                "dimensions": 1024,
            },
        }
    )
    return payload


def write_payload(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_evidence_requires_exact_pr_head_and_metadata(tmp_path: Path) -> None:
    path = tmp_path / "environment.json"
    write_payload(path, valid_payload())
    validate_evidence(path, COMMIT)
    with pytest.raises(ValueError, match="does not match PR head"):
        validate_evidence(path, "b" * 40)


@pytest.mark.parametrize("field", ["evidence_type", "run_id", "config_id", "captured_at", "execution_command", "exit_code", "vm_state", "asfnps_poc_comparison"])
def test_evidence_rejects_missing_metadata(tmp_path: Path, field: str) -> None:
    payload = valid_payload()
    del payload[field]
    path = tmp_path / "smoke-path.json"
    write_payload(path, payload)
    with pytest.raises(ValueError, match="required fields missing"):
        validate_evidence(path, COMMIT)


@pytest.mark.parametrize("field_path", ENVIRONMENT_REQUIRED_PATHS)
def test_environment_evidence_rejects_each_missing_required_field(
    tmp_path: Path, field_path: tuple[str, ...]
) -> None:
    payload = valid_environment_payload()
    parent = payload
    for key in field_path[:-1]:
        parent = parent[key]
    del parent[field_path[-1]]
    path = tmp_path / "environment.json"
    write_payload(path, payload)
    with pytest.raises(ValueError, match="environment required field missing"):
        validate_evidence(path, COMMIT)


def test_environment_evidence_accepts_complete_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "environment.json"
    write_payload(path, valid_environment_payload())
    validate_evidence(path, COMMIT)


def test_environment_evidence_rejects_asfnps_poc_baseline_mismatch(tmp_path: Path) -> None:
    payload = valid_environment_payload()
    payload["asfnps_poc_comparison"]["current_sha256"] = "d" * 64
    path = tmp_path / "environment.json"
    write_payload(path, payload)
    with pytest.raises(ValueError, match="ASFNPS poc baseline does not match"):
        validate_evidence(path, COMMIT)


def test_smoke_evidence_rejects_asfnps_poc_baseline_mismatch(tmp_path: Path) -> None:
    payload = valid_payload()
    payload["asfnps_poc_comparison"]["current_sha256"] = "d" * 64
    path = tmp_path / "smoke-path.json"
    write_payload(path, payload)
    with pytest.raises(ValueError, match="ASFNPS poc baseline does not match"):
        validate_evidence(path, COMMIT)
