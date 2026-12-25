import json
from pathlib import Path

import pytest

from poc.scripts.verify_phase2_capacity import validate


COMMIT = "a" * 40
DATASET_SHA = "b" * 64
CONFIGS = [
    "chunk300-overlap0",
    "chunk300-overlap50",
    "chunk700-overlap0",
    "chunk700-overlap100",
]


def candidate(config_id: str) -> dict:
    return {
        "config_id": config_id,
        "sample_article_count": 6,
        "source_characters": 60_000,
        "chunk_count": 100,
        "embedding_count": 100,
        "overlap_duplicated_characters": 1_000,
        "article_table_bytes": 160_000,
        "article_index_bytes": 40_000,
        "article_total_bytes": 200_000,
        "chunk_table_bytes": 500_000,
        "chunk_index_bytes": 300_000,
        "chunk_total_bytes": 800_000,
        "projection": {
            "config_id": config_id,
            "reference_articles": 1_000,
            "reference_characters_per_article": 16_000,
            "reference_source_characters": 16_000_000,
            "measured_source_characters": 60_000,
            "measured_article_count": 6,
            "projected_chunk_count": 26_667,
            "projected_embedding_count": 26_667,
            "projected_article_table_bytes": 42_666_667,
            "projected_article_index_bytes": 6_666_667,
            "projected_chunk_table_bytes": 133_335_000,
            "projected_chunk_index_bytes": 80_001_000,
            "projected_total_bytes": 262_669_334,
            "projection_method": "article-table by source chars; article-index by article rows; chunk table/index by projected chunk rows",
        },
        "long_articles": [
            {
                "article_id": 123,
                "source_characters": 20_500,
                "chunk_count": 35,
                "overlap_duplicated_characters": 100,
            }
        ],
    }


def evidence() -> dict:
    return {
        "run_id": "run-1",
        "target_git_commit": COMMIT,
        "config_id": "phase2-capacity",
        "captured_at": "2026-09-11T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.phase2_capacity",
        "exit_code": 0,
        "vm_state": {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"},
        "status": "ok",
        "dataset_version": "tuning-v1",
        "dataset_sha256": DATASET_SHA,
        "candidate_count": 4,
        "sample_article_count": 6,
        "published_article_count": 70,
        "long_article_count": 1,
        "candidates": [candidate(config_id) for config_id in CONFIGS],
        "runtime_database_modified": False,
    }


def write(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "capacity.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_verifier_accepts_safe_capacity_evidence(tmp_path: Path) -> None:
    assert validate(write(tmp_path, evidence()), COMMIT)["candidate_count"] == 4


def test_verifier_rejects_text_content_in_candidate_evidence(tmp_path: Path) -> None:
    payload = evidence()
    payload["candidates"][0]["content"] = "must not be retained"
    with pytest.raises(ValueError, match="unexpected candidate capacity fields"):
        validate(write(tmp_path, payload), COMMIT)


def test_verifier_requires_runtime_tables_to_remain_unmodified(tmp_path: Path) -> None:
    payload = evidence()
    payload["runtime_database_modified"] = True
    with pytest.raises(ValueError, match="must not modify runtime ARBW tables"):
        validate(write(tmp_path, payload), COMMIT)


def test_verifier_rejects_inconsistent_physical_storage_totals(tmp_path: Path) -> None:
    payload = evidence()
    payload["candidates"][0]["chunk_total_bytes"] += 1
    with pytest.raises(ValueError, match="chunk storage components do not add up"):
        validate(write(tmp_path, payload), COMMIT)
