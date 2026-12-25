#!/usr/bin/env python3
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

from arbw_poc.sensitive_scan import scan_paths


REQUIRED_FIELDS = {
    "evidence_type",
    "run_id",
    "target_git_commit",
    "config_id",
    "captured_at",
    "execution_command",
    "exit_code",
    "vm_state",
    "asfnps_poc_comparison",
}
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ENVIRONMENT_REQUIRED_PATHS = (
    ("host_measurement_captured_at",),
    ("lima_version",),
    ("luna_host_os", "product_name"),
    ("luna_host_os", "product_version"),
    ("luna_host_os", "build_version"),
    ("lima_vm", "name"),
    ("lima_vm", "vcpus"),
    ("lima_vm", "memory_bytes"),
    ("lima_vm", "disk_bytes"),
    ("lima_vm", "guest_os"),
    ("python", "version"),
    ("postgresql", "version"),
    ("pgvector", "version"),
    ("model", "model_id"),
    ("model", "model_revision"),
    ("model", "dimensions"),
    ("host_resources", "cpu", "logical_count"),
    ("host_resources", "cpu", "usage"),
    ("host_resources", "cpu", "load_average_1m"),
    ("host_resources", "memory", "total_bytes"),
    ("host_resources", "memory", "available_bytes"),
)


def required_value(payload: dict, path: tuple[str, ...]) -> object:
    value: object = payload
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"environment required field missing: {'.'.join(path)}")
        value = value[key]
    if value is None or value == "":
        raise ValueError(f"environment required field missing: {'.'.join(path)}")
    return value


def validate_poc_comparison(payload: dict, path: Path) -> None:
    comparison = payload["asfnps_poc_comparison"]
    if not isinstance(comparison, dict):
        raise ValueError(f"{path.name}: ASFNPS poc comparison is invalid")
    missing = sorted(
        {"unchanged", "baseline_sha256", "current_sha256"} - comparison.keys()
    )
    if missing:
        raise ValueError(
            f"{path.name}: ASFNPS poc comparison fields missing: {', '.join(missing)}"
        )
    if (
        comparison["unchanged"] is not True
        or not isinstance(comparison["baseline_sha256"], str)
        or not isinstance(comparison["current_sha256"], str)
        or not SHA256_PATTERN.fullmatch(comparison["baseline_sha256"])
        or not SHA256_PATTERN.fullmatch(comparison["current_sha256"])
        or comparison["baseline_sha256"] != comparison["current_sha256"]
    ):
        raise ValueError(f"{path.name}: ASFNPS poc baseline does not match")


def validate_evidence(path: Path, expected_commit: str) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    missing = sorted(REQUIRED_FIELDS - payload.keys())
    if missing:
        raise ValueError(f"{path.name}: required fields missing: {', '.join(missing)}")
    if not SHA_PATTERN.fullmatch(expected_commit) or payload["target_git_commit"] != expected_commit:
        raise ValueError(f"{path.name}: target_git_commit does not match PR head")
    for field in ("run_id", "config_id", "execution_command"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise ValueError(f"{path.name}: {field} must be non-empty")
    datetime.fromisoformat(payload["captured_at"])
    if payload["exit_code"] != 0:
        raise ValueError(f"{path.name}: exit_code must be zero")
    state = payload["vm_state"]
    if not isinstance(state, dict) or not {"aixiac", "arbw-poc", "poc"}.issubset(state):
        raise ValueError(f"{path.name}: VM state is incomplete")
    if state["aixiac"] != "stopped" or state["poc"] != "running_unchanged":
        raise ValueError(f"{path.name}: ASFNPS non-interference state is not satisfied")
    if state["arbw-poc"] != "running":
        raise ValueError(f"{path.name}: ARBW PoC VM is not running")
    validate_poc_comparison(payload, path)
    if payload["evidence_type"] == "environment":
        for required_path in ENVIRONMENT_REQUIRED_PATHS:
            required_value(payload, required_path)
        datetime.fromisoformat(payload["host_measurement_captured_at"])
        if payload["lima_version"] != "2.2.0":
            raise ValueError(f"{path.name}: unexpected Lima version")
        if payload["lima_vm"] != {
            "name": "arbw-poc",
            "vcpus": 2,
            "memory_bytes": 4_294_967_296,
            "disk_bytes": 42_949_672_960,
            "guest_os": payload["lima_vm"]["guest_os"],
        }:
            raise ValueError(f"{path.name}: unexpected fixed Lima VM condition")
        model = payload["model"]
        if (
            set(model) != {"model_id", "model_revision", "dimensions"}
            or model["model_id"] != "qwen3-embedding:0.6b"
            or model["dimensions"] != 1024
            or not SHA256_PATTERN.fullmatch(str(model["model_revision"]))
        ):
            raise ValueError(f"{path.name}: unexpected fixed Ollama condition")
    elif payload["evidence_type"] != "smoke":
        raise ValueError(f"{path.name}: unsupported evidence_type")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        for path in args.paths:
            validate_evidence(path, args.expected_commit)
        roots = {path.parent.resolve() for path in args.paths}
        findings = [finding for root in roots for finding in scan_paths(root)]
        if findings:
            details = ", ".join(f"{path}:{label}" for path, label in findings)
            raise ValueError(f"sensitive evidence detected: {details}")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"evidence verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"verified evidence files: {len(args.paths)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
