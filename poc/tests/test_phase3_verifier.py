import json
from pathlib import Path

import pytest

from poc.scripts.verify_phase3_acceptance import validate


COMMIT = "a" * 40
SHA = "b" * 64


def performance() -> dict:
    return {
        "attempt_count": 100,
        "success_count": 100,
        "failure_count": 0,
        "within_2000ms": 96,
        "pass": True,
        "p50_ms": 100.0,
        "p95_ms": 150.0,
        "p99_ms": 180.0,
        "max_ms": 200.0,
        "percentile_method": "nearest-rank: sort ascending and select ceil(p*N), 1-based",
        "latency_population": "successful measured requests only; failures counted separately",
    }


def candidate(config_id: str) -> dict:
    return {
        "config_id": config_id,
        "result_limit": 5,
        "dataset_version": "acceptance-v1",
        "dataset_sha256": SHA,
        "warmup": {
            "attempt_count": 20,
            "success_count": 20,
            "failure_count": 0,
            "excluded_from_acceptance": True,
        },
        "quality": {
            "top5_hits": 19,
            "query_count": 20,
            "pass": True,
            "queries": [
                {"id": f"A-{index:02d}", "top5_hit": index != 20}
                for index in range(1, 21)
            ],
        },
        "performance": performance(),
    }


def evidence() -> dict:
    return {
        "run_id": "run-1",
        "target_git_commit": COMMIT,
        "config_id": "phase3-acceptance",
        "captured_at": "2026-09-11T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.phase3_runner",
        "exit_code": 0,
        "vm_state": {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"},
        "status": "ok",
        "dataset_version": "acceptance-v1",
        "dataset_sha256": SHA,
        "published_article_count": 70,
        "candidate_count": 2,
        "result_limit": 5,
        "candidates": [
            candidate("chunk700-overlap0"),
            candidate("chunk700-overlap100"),
        ],
        "restore_status": "restored",
        "end_state_configuration": "chunk800-overlap0",
    }


def write(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "phase3.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_verifier_accepts_safe_phase3_evidence(tmp_path: Path) -> None:
    assert validate(write(tmp_path, evidence()), COMMIT)["candidate_count"] == 2


def test_verifier_does_not_require_quality_or_performance_to_pass(tmp_path: Path) -> None:
    payload = evidence()
    payload["candidates"][0]["quality"]["top5_hits"] = 17
    payload["candidates"][0]["quality"]["pass"] = False
    payload["candidates"][0]["performance"]["within_2000ms"] = 94
    payload["candidates"][0]["performance"]["pass"] = False
    assert validate(write(tmp_path, payload), COMMIT)["candidates"][0]["quality"]["pass"] is False


def test_verifier_rejects_query_text_or_article_ids_in_evidence(tmp_path: Path) -> None:
    payload = evidence()
    payload["candidates"][0]["quality"]["queries"][0]["query"] = "must not leak"
    with pytest.raises(ValueError, match="unsafe or malformed"):
        validate(write(tmp_path, payload), COMMIT)


def test_verifier_requires_runtime_restore(tmp_path: Path) -> None:
    payload = evidence()
    payload["restore_status"] = "restore_failed"
    with pytest.raises(ValueError, match="not restored"):
        validate(write(tmp_path, payload), COMMIT)
