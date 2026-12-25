import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from math import ceil
import json
from pathlib import Path
import shlex
import sys
from urllib.parse import urlparse
import uuid

import httpx

from .dataset import validate_dataset


@dataclass(frozen=True)
class EvaluationContext:
    run_id: str
    target_git_commit: str
    config_id: str
    execution_command: str
    vm_state: dict[str, str]


def percentile_nearest_rank(values: list[float], percent: float) -> float:
    """Return the nearest-rank percentile: sorted_values[ceil(p * N) - 1]."""
    if not values:
        raise ValueError("values must not be empty")
    if not 0 < percent <= 1:
        raise ValueError("percent must be in (0, 1]")
    ordered = sorted(values)
    return ordered[ceil(percent * len(ordered)) - 1]


def summarize_performance(attempts: list[float | None]) -> dict:
    successful = [value for value in attempts if value is not None]
    failure_count = len(attempts) - len(successful)
    within_2000 = sum(value <= 2000 for value in successful)
    return {
        "attempt_count": len(attempts),
        "success_count": len(successful),
        "failure_count": failure_count,
        "within_2000ms": within_2000,
        "pass": len(attempts) == 100 and len(successful) == 100 and within_2000 >= 95,
        "p50_ms": percentile_nearest_rank(successful, 0.50) if successful else None,
        "p95_ms": percentile_nearest_rank(successful, 0.95) if successful else None,
        "p99_ms": percentile_nearest_rank(successful, 0.99) if successful else None,
        "max_ms": max(successful) if successful else None,
        "percentile_method": "nearest-rank: sort ascending and select ceil(p*N), 1-based",
        "latency_population": "successful measured requests only; failures counted separately",
    }


def validate_search_payload(payload: dict, expected_limit: int) -> None:
    if payload.get("requested_limit") != 20:
        raise ValueError("caller request limit must remain 20 for DOPEN-02 comparison")
    if payload.get("applied_limit") != expected_limit:
        raise ValueError("ARBW applied limit does not match the evaluated configuration")
    if len(payload.get("results", [])) > expected_limit:
        raise ValueError("ARBW returned more results than its configured limit")


async def evaluate(
    dataset: dict,
    base_url: str,
    context: EvaluationContext,
    arbw_result_limit: int,
) -> dict:
    parsed = urlparse(base_url)
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("ARBW evaluation endpoint must be loopback-only")
    if arbw_result_limit not in {5, 10, 20}:
        raise ValueError("ARBW result limit must be 5, 10, or 20")
    queries = validate_dataset(dataset, expected_kind="acceptance")
    quality_hits = 0
    per_query = []
    measured_attempts: list[float | None] = []
    warmup_success = 0
    warmup_failure = 0
    async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
        for item in queries:
            response = await client.post("/search", json={"query": item["query"], "limit": 20})
            if response.is_error:
                warmup_failure += 1
                continue
            validate_search_payload(response.json(), arbw_result_limit)
            warmup_success += 1

        for repeat in range(5):
            for item in queries:
                response = await client.post("/search", json={"query": item["query"], "limit": 20})
                if response.is_error:
                    measured_attempts.append(None)
                    if repeat == 0:
                        per_query.append({"id": item["id"], "top5_hit": False})
                    continue
                payload = response.json()
                validate_search_payload(payload, arbw_result_limit)
                measured_attempts.append(float(payload["total_ms"]))
                if repeat == 0:
                    returned = {
                        (row["article_id"], row["chunk_index"])
                        for row in payload["results"][:5]
                    }
                    gold = {
                        (row["article_id"], row["chunk_index"])
                        for row in item["gold_chunks"]
                    }
                    hit = bool(returned.intersection(gold))
                    quality_hits += int(hit)
                    per_query.append({"id": item["id"], "top5_hit": hit})

    return {
        "run_id": context.run_id,
        "target_git_commit": context.target_git_commit,
        "config_id": context.config_id,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": context.execution_command,
        "exit_code": 0,
        "vm_state": context.vm_state,
        "status": "complete",
        "dataset_version": dataset.get("dataset_version"),
        "dataset_sha256": dataset.get("dataset_sha256"),
        "warmup": {
            "attempt_count": 20,
            "success_count": warmup_success,
            "failure_count": warmup_failure,
            "excluded_from_acceptance": True,
        },
        "quality": {
            "top5_hits": quality_hits,
            "query_count": 20,
            "pass": quality_hits >= 18,
            "queries": per_query,
        },
        "performance": summarize_performance(measured_attempts),
        "result_limit_comparison": {
            "caller_requested_limit": 20,
            "arbw_applied_limit": arbw_result_limit,
            "measured_attempt_count": 100,
            "population": "five measured rounds over the same 20-query acceptance set",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--base-url", default="http://127.0.0.1:18080")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--config-id", required=True)
    parser.add_argument("--arbw-result-limit", type=int, choices=[5, 10, 20], required=True)
    parser.add_argument("--vm-state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    context = EvaluationContext(
        run_id=args.run_id or str(uuid.uuid4()),
        target_git_commit=args.target_git_commit,
        config_id=args.config_id,
        execution_command=shlex.join(sys.argv),
        vm_state=json.loads(args.vm_state.read_text(encoding="utf-8")),
    )
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    try:
        result = asyncio.run(
            evaluate(dataset, args.base_url, context, args.arbw_result_limit)
        )
    except Exception as exc:
        result = {
            "run_id": context.run_id,
            "target_git_commit": context.target_git_commit,
            "config_id": context.config_id,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "execution_command": context.execution_command,
            "exit_code": 1,
            "vm_state": context.vm_state,
            "status": "error",
            "error_type": type(exc).__name__,
        }
        exit_code = 1
    else:
        exit_code = 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": result["status"], "run_id": context.run_id}))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
