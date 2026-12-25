import json
from pathlib import Path

import pytest

from poc.scripts.verify_phase2_quality import validate


COMMIT = "a" * 40
DATASET_SHA = "b" * 64
CONFIGS = [
    "chunk300-overlap0",
    "chunk300-overlap50",
    "chunk700-overlap0",
    "chunk700-overlap100",
]


def evidence() -> dict:
    queries = [
        {
            "id": f"Q{i}",
            "top1_hit": True,
            "top5_hit": True,
            "top1_article_id": i,
            "top5_article_ids": [i],
        }
        for i in range(1, 7)
    ]
    return {
        "run_id": "run-1",
        "target_git_commit": COMMIT,
        "config_id": "phase2-tuning-quality",
        "captured_at": "2026-09-11T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.phase2_quality",
        "exit_code": 0,
        "vm_state": {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"},
        "status": "ok",
        "dataset_version": "tuning-v1",
        "dataset_sha256": DATASET_SHA,
        "candidate_count": 4,
        "selected_article_count": 6,
        "candidates": [
            {
                "config_id": config,
                "indexed_article_count": 6,
                "query_count": 6,
                "top1_hits": 6,
                "top5_hits": 6,
                "queries": queries,
            }
            for config in CONFIGS
        ],
        "restore_status": "restored",
        "end_state_configuration": "chunk800-overlap0",
    }


def write(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "quality.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_verifier_accepts_safe_quality_evidence(tmp_path: Path) -> None:
    assert validate(write(tmp_path, evidence()), COMMIT)["restore_status"] == "restored"


def test_verifier_rejects_query_text_even_when_everything_else_is_valid(tmp_path: Path) -> None:
    payload = evidence()
    payload["candidates"][0]["queries"][0]["query"] = "must never leave tuning.json"
    with pytest.raises(ValueError, match="unexpected query result fields"):
        validate(write(tmp_path, payload), COMMIT)


def test_verifier_rejects_an_unrestored_runtime(tmp_path: Path) -> None:
    payload = evidence()
    payload["restore_status"] = "restore_failed"
    with pytest.raises(ValueError, match="runtime state was not restored"):
        validate(write(tmp_path, payload), COMMIT)
