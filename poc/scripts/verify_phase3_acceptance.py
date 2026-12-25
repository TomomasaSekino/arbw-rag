#!/usr/bin/env python3
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys


SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
EXPECTED_CONFIGS = ["chunk700-overlap0", "chunk700-overlap100"]
TOP_FIELDS = {
    "run_id", "target_git_commit", "config_id", "captured_at", "execution_command",
    "exit_code", "vm_state", "status", "dataset_version", "dataset_sha256",
    "published_article_count", "candidate_count", "result_limit", "candidates",
    "restore_status", "end_state_configuration",
}
CANDIDATE_FIELDS = {
    "config_id", "result_limit", "dataset_version", "dataset_sha256",
    "warmup", "quality", "performance",
}
WARMUP_FIELDS = {"attempt_count", "success_count", "failure_count", "excluded_from_acceptance"}
QUALITY_FIELDS = {"top5_hits", "query_count", "pass", "queries"}
QUERY_FIELDS = {"id", "top5_hit"}
PERFORMANCE_FIELDS = {
    "attempt_count", "success_count", "failure_count", "within_2000ms", "pass",
    "p50_ms", "p95_ms", "p99_ms", "max_ms", "percentile_method", "latency_population",
}


def integer(value, label: str, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{label} is invalid")
    return value


def validate(path: Path, expected_commit: str) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if set(payload) != TOP_FIELDS:
        raise ValueError("unexpected Phase 3 evidence fields")
    if not SHA40.fullmatch(expected_commit) or payload["target_git_commit"] != expected_commit:
        raise ValueError("target commit mismatch")
    if payload["status"] != "ok" or payload["exit_code"] != 0:
        raise ValueError("Phase 3 run did not complete")
    if payload["config_id"] != "phase3-acceptance":
        raise ValueError("unexpected config_id")
    datetime.fromisoformat(payload["captured_at"])
    if payload["dataset_version"] != "acceptance-v1":
        raise ValueError("unexpected acceptance dataset version")
    if not SHA256.fullmatch(str(payload["dataset_sha256"])):
        raise ValueError("dataset SHA is invalid")
    integer(payload["published_article_count"], "published_article_count", 1)
    if payload["candidate_count"] != 2 or payload["result_limit"] != 5:
        raise ValueError("unexpected Phase 3 candidate/result-limit contract")
    if payload["restore_status"] != "restored":
        raise ValueError("runtime database was not restored")
    if not isinstance(payload["end_state_configuration"], str) or not payload["end_state_configuration"]:
        raise ValueError("end state configuration is missing")

    state = payload["vm_state"]
    if not isinstance(state, dict) or state.keys() != {"aixiac", "arbw-poc", "poc"}:
        raise ValueError("VM state is incomplete")
    if state["aixiac"] != "stopped" or state["arbw-poc"] != "running" or state["poc"] != "running_unchanged":
        raise ValueError("VM non-interference contract is not satisfied")

    candidates = payload["candidates"]
    if not isinstance(candidates, list) or [row.get("config_id") for row in candidates] != EXPECTED_CONFIGS:
        raise ValueError("candidate configuration set/order changed")
    for row in candidates:
        if set(row) != CANDIDATE_FIELDS:
            raise ValueError("unexpected candidate fields")
        if row["result_limit"] != 5:
            raise ValueError("candidate result limit changed")
        if row["dataset_version"] != payload["dataset_version"] or row["dataset_sha256"] != payload["dataset_sha256"]:
            raise ValueError("candidate dataset identity changed")

        warmup = row["warmup"]
        if set(warmup) != WARMUP_FIELDS or warmup["attempt_count"] != 20 or warmup["excluded_from_acceptance"] is not True:
            raise ValueError("warmup contract changed")
        integer(warmup["success_count"], "warmup success")
        integer(warmup["failure_count"], "warmup failure")
        if warmup["success_count"] + warmup["failure_count"] != 20:
            raise ValueError("warmup accounting changed")

        quality = row["quality"]
        if set(quality) != QUALITY_FIELDS or quality["query_count"] != 20:
            raise ValueError("quality contract changed")
        hits = integer(quality["top5_hits"], "top5_hits")
        if hits > 20 or quality["pass"] is not (hits >= 18):
            raise ValueError("quality pass calculation changed")
        queries = quality["queries"]
        if not isinstance(queries, list) or len(queries) != 20:
            raise ValueError("query result count changed")
        ids = []
        for item in queries:
            if set(item) != QUERY_FIELDS or not isinstance(item["id"], str) or not isinstance(item["top5_hit"], bool):
                raise ValueError("unsafe or malformed per-query evidence")
            ids.append(item["id"])
        if len(set(ids)) != 20:
            raise ValueError("query IDs are not unique")

        performance = row["performance"]
        if set(performance) != PERFORMANCE_FIELDS or performance["attempt_count"] != 100:
            raise ValueError("performance contract changed")
        successes = integer(performance["success_count"], "success_count")
        failures = integer(performance["failure_count"], "failure_count")
        within = integer(performance["within_2000ms"], "within_2000ms")
        if successes + failures != 100 or within > successes:
            raise ValueError("performance accounting changed")
        expected_pass = successes == 100 and within >= 95
        if performance["pass"] is not expected_pass:
            raise ValueError("performance pass calculation changed")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    try:
        payload = validate(args.evidence, args.expected_commit)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Phase 3 evidence verification failed: {exc}", file=sys.stderr)
        return 1
    print("PHASE3_ACCEPTANCE_EVIDENCE=verified")
    print(f"dataset_version={payload['dataset_version']}")
    print(f"published_article_count={payload['published_article_count']}")
    for row in payload["candidates"]:
        print(
            f"candidate={row['config_id']} top5={row['quality']['top5_hits']}/20 "
            f"quality_pass={str(row['quality']['pass']).lower()} "
            f"p95_ms={row['performance']['p95_ms']} "
            f"performance_pass={str(row['performance']['pass']).lower()}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
