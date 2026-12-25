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
    "run_id",
    "target_git_commit",
    "config_id",
    "captured_at",
    "execution_command",
    "exit_code",
    "vm_state",
    "status",
    "dataset_version",
    "dataset_sha256",
    "candidate_count",
    "selected_article_count",
    "candidates",
    "restore_status",
    "end_state_configuration",
}
CANDIDATE_FIELDS = {
    "config_id",
    "indexed_article_count",
    "query_count",
    "top1_hits",
    "top5_hits",
    "queries",
}
QUERY_FIELDS = {"id", "top1_hit", "top5_hit", "top1_article_id", "top5_article_ids"}


def validate(path: Path, expected_commit: str) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if set(payload) != TOP_FIELDS:
        raise ValueError("unexpected Phase 2 quality evidence fields")
    if not SHA40.fullmatch(expected_commit) or payload["target_git_commit"] != expected_commit:
        raise ValueError("target commit mismatch")
    if payload["status"] != "ok" or payload["exit_code"] != 0:
        raise ValueError("quality run did not complete successfully")
    if payload["config_id"] != "phase2-tuning-quality":
        raise ValueError("unexpected evidence config_id")
    datetime.fromisoformat(payload["captured_at"])
    if not SHA256.fullmatch(str(payload["dataset_sha256"])):
        raise ValueError("dataset SHA-256 is invalid")
    if payload["candidate_count"] != 4 or payload["selected_article_count"] != 6:
        raise ValueError("unexpected Phase 2 quality population")
    if payload["restore_status"] != "restored":
        raise ValueError("runtime state was not restored")
    if not isinstance(payload["end_state_configuration"], str) or not payload["end_state_configuration"]:
        raise ValueError("end state configuration is missing")
    state = payload["vm_state"]
    if not isinstance(state, dict) or state.keys() != {"aixiac", "arbw-poc", "poc"}:
        raise ValueError("VM state is incomplete")
    if state["aixiac"] != "stopped" or state["poc"] != "running_unchanged" or state["arbw-poc"] != "running":
        raise ValueError("VM non-interference contract is not satisfied")

    candidates = payload["candidates"]
    if not isinstance(candidates, list) or [row.get("config_id") for row in candidates] != EXPECTED_CONFIGS:
        raise ValueError("candidate configuration set/order changed")
    for candidate in candidates:
        if set(candidate) != CANDIDATE_FIELDS:
            raise ValueError("unexpected candidate evidence fields")
        if candidate["indexed_article_count"] != 6 or candidate["query_count"] != 6:
            raise ValueError("candidate population changed")
        for field in ("top1_hits", "top5_hits"):
            if not isinstance(candidate[field], int) or not 0 <= candidate[field] <= 6:
                raise ValueError("invalid quality hit count")
        queries = candidate["queries"]
        if not isinstance(queries, list) or len(queries) != 6:
            raise ValueError("query result population changed")
        identifiers = []
        for record in queries:
            if set(record) != QUERY_FIELDS:
                raise ValueError("unexpected query result fields")
            identifiers.append(record["id"])
            if not isinstance(record["top1_hit"], bool) or not isinstance(record["top5_hit"], bool):
                raise ValueError("query hit fields must be booleans")
            if record["top1_article_id"] is not None and not isinstance(record["top1_article_id"], int):
                raise ValueError("top1_article_id must be integer or null")
            if not isinstance(record["top5_article_ids"], list) or any(
                not isinstance(value, int) for value in record["top5_article_ids"]
            ):
                raise ValueError("top5_article_ids must be integer IDs")
            if len(record["top5_article_ids"]) > 5:
                raise ValueError("more than five search hits were retained")
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("query IDs must be unique per candidate")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    try:
        payload = validate(args.evidence, args.expected_commit)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Phase 2 quality evidence verification failed: {exc}", file=sys.stderr)
        return 1
    print("PHASE2_TUNING_QUALITY_EVIDENCE=verified")
    print(f"dataset_version={payload['dataset_version']}")
    print(f"candidate_count={payload['candidate_count']}")
    print(f"selected_article_count={payload['selected_article_count']}")
    print(f"restore_status={payload['restore_status']}")
    for row in payload["candidates"]:
        print(f"candidate={row['config_id']} top1={row['top1_hits']}/6 top5={row['top5_hits']}/6")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
