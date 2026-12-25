#!/usr/bin/env python3
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
EXPECTED_CONFIGS = [
    "chunk300-overlap0",
    "chunk300-overlap50",
    "chunk700-overlap0",
    "chunk700-overlap100",
]
TOP_FIELDS = {
    "run_id", "target_git_commit", "config_id", "captured_at", "execution_command",
    "exit_code", "vm_state", "status", "dataset_version", "dataset_sha256",
    "candidate_count", "sample_article_count", "published_article_count",
    "long_article_count", "candidates", "runtime_database_modified",
}
CANDIDATE_FIELDS = {
    "config_id", "sample_article_count", "source_characters", "chunk_count",
    "embedding_count", "overlap_duplicated_characters", "article_table_bytes",
    "article_index_bytes", "article_total_bytes", "chunk_table_bytes",
    "chunk_index_bytes", "chunk_total_bytes", "projection", "long_articles",
}
PROJECTION_FIELDS = {
    "config_id", "reference_articles", "reference_characters_per_article",
    "reference_source_characters", "measured_source_characters", "measured_article_count",
    "projected_chunk_count", "projected_embedding_count", "projected_article_table_bytes",
    "projected_article_index_bytes", "projected_chunk_table_bytes",
    "projected_chunk_index_bytes", "projected_total_bytes", "projection_method",
}
LONG_FIELDS = {"article_id", "source_characters", "chunk_count", "overlap_duplicated_characters"}


def positive_int(value, label: str, allow_zero: bool = False) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{label} must be an integer")
    if value < (0 if allow_zero else 1):
        raise ValueError(f"{label} is out of range")
    return value


def validate(path: Path, expected_commit: str) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if set(payload) != TOP_FIELDS:
        raise ValueError("unexpected Phase 2 capacity evidence fields")
    if not SHA40.fullmatch(expected_commit) or payload["target_git_commit"] != expected_commit:
        raise ValueError("target commit mismatch")
    if payload["status"] != "ok" or payload["exit_code"] != 0:
        raise ValueError("capacity run did not complete successfully")
    if payload["config_id"] != "phase2-capacity":
        raise ValueError("unexpected evidence config_id")
    datetime.fromisoformat(payload["captured_at"])
    if not SHA256.fullmatch(str(payload["dataset_sha256"])):
        raise ValueError("dataset SHA-256 is invalid")
    if payload["candidate_count"] != 4 or payload["sample_article_count"] != 6:
        raise ValueError("unexpected capacity population")
    if payload["runtime_database_modified"] is not False:
        raise ValueError("capacity measurement must not modify runtime ARBW tables")
    positive_int(payload["published_article_count"], "published_article_count")
    positive_int(payload["long_article_count"], "long_article_count", allow_zero=True)
    state = payload["vm_state"]
    if not isinstance(state, dict) or state.keys() != {"aixiac", "arbw-poc", "poc"}:
        raise ValueError("VM state is incomplete")
    if state["aixiac"] != "stopped" or state["poc"] != "running_unchanged" or state["arbw-poc"] != "running":
        raise ValueError("VM non-interference contract is not satisfied")

    candidates = payload["candidates"]
    if not isinstance(candidates, list) or [row.get("config_id") for row in candidates] != EXPECTED_CONFIGS:
        raise ValueError("candidate configuration set/order changed")
    for row in candidates:
        if set(row) != CANDIDATE_FIELDS:
            raise ValueError("unexpected candidate capacity fields")
        if row["sample_article_count"] != 6:
            raise ValueError("sample article count changed")
        for field in (
            "source_characters", "chunk_count", "embedding_count", "article_table_bytes",
            "article_index_bytes", "article_total_bytes", "chunk_table_bytes",
            "chunk_index_bytes", "chunk_total_bytes",
        ):
            positive_int(row[field], field)
        if row["article_total_bytes"] != row["article_table_bytes"] + row["article_index_bytes"]:
            raise ValueError("article storage components do not add up")
        if row["chunk_total_bytes"] != row["chunk_table_bytes"] + row["chunk_index_bytes"]:
            raise ValueError("chunk storage components do not add up")
        positive_int(row["overlap_duplicated_characters"], "overlap_duplicated_characters", allow_zero=True)
        if row["embedding_count"] != row["chunk_count"]:
            raise ValueError("embedding count must equal chunk count")

        projection = row["projection"]
        if not isinstance(projection, dict) or set(projection) != PROJECTION_FIELDS:
            raise ValueError("unexpected projection fields")
        if projection["config_id"] != row["config_id"]:
            raise ValueError("projection config mismatch")
        if projection["reference_articles"] != 1000 or projection["reference_characters_per_article"] != 16000:
            raise ValueError("reference capacity changed")
        if projection["reference_source_characters"] != 16_000_000:
            raise ValueError("reference source-character population changed")
        if projection["measured_article_count"] != 6:
            raise ValueError("projection article count changed")
        projected_fields = (
            "projected_chunk_count", "projected_embedding_count", "projected_article_table_bytes",
            "projected_article_index_bytes", "projected_chunk_table_bytes",
            "projected_chunk_index_bytes", "projected_total_bytes",
        )
        for field in projected_fields:
            positive_int(projection[field], field)
        component_total = (
            projection["projected_article_table_bytes"]
            + projection["projected_article_index_bytes"]
            + projection["projected_chunk_table_bytes"]
            + projection["projected_chunk_index_bytes"]
        )
        if projection["projected_total_bytes"] != component_total:
            raise ValueError("projected storage components do not add up")

        long_rows = row["long_articles"]
        if not isinstance(long_rows, list) or len(long_rows) != payload["long_article_count"]:
            raise ValueError("long article population changed between candidates")
        for item in long_rows:
            if not isinstance(item, dict) or set(item) != LONG_FIELDS:
                raise ValueError("unexpected long article fields")
            positive_int(item["article_id"], "article_id")
            if positive_int(item["source_characters"], "source_characters") <= 16000:
                raise ValueError("long article does not exceed 16000 characters")
            positive_int(item["chunk_count"], "chunk_count")
            positive_int(item["overlap_duplicated_characters"], "overlap", allow_zero=True)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    try:
        payload = validate(args.evidence, args.expected_commit)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Phase 2 capacity evidence verification failed: {exc}", file=sys.stderr)
        return 1
    print("PHASE2_CAPACITY_EVIDENCE=verified")
    print(f"dataset_version={payload['dataset_version']}")
    print(f"sample_article_count={payload['sample_article_count']}")
    print(f"published_article_count={payload['published_article_count']}")
    print(f"long_article_count={payload['long_article_count']}")
    for row in payload["candidates"]:
        projection = row["projection"]
        measured = row["article_total_bytes"] + row["chunk_total_bytes"]
        print(
            f"candidate={row['config_id']} chunks={row['chunk_count']} "
            f"measured_bytes={measured} projected_total_bytes={projection['projected_total_bytes']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
