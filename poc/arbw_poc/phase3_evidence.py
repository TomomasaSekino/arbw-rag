from __future__ import annotations

from datetime import datetime
from math import ceil
import re
from typing import Any

from .dataset import validate_dataset
from .generation import FIXED_MODEL_ID


SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
EXPECTED_CONFIGS = ["chunk700-overlap0", "chunk700-overlap100"]
REQUEST_FIELDS = {
    "phase",
    "round",
    "query_id",
    "started_at",
    "completed_at",
    "success",
    "http_status",
    "error_type",
    "request_id",
    "requested_limit",
    "applied_limit",
    "returned_count",
    "embed_ms",
    "vector_ms",
    "format_ms",
    "server_total_ms",
    "e2e_ms",
    "results",
}
RESULT_FIELDS = {"rank", "article_id", "chunk_index"}
OLLAMA_OBSERVATION_FIELDS = {
    "stage",
    "observed_at",
    "success",
    "error_type",
    "loaded_models",
}
OLLAMA_ENVIRONMENT_FIELDS = {
    "observation_count",
    "observation_failure_count",
    "other_model_observed",
    "performance_evaluable",
    "observations",
}
EXPECTED_OLLAMA_STAGES = [
    "before_warmup",
    "after_warmup",
    *[
        stage
        for round_number in range(1, 6)
        for stage in (f"before_round_{round_number}", f"after_round_{round_number}")
    ],
]


def ranked_result_refs(payload: dict[str, Any]) -> list[dict[str, int]]:
    return [
        {
            "rank": rank,
            "article_id": int(row["article_id"]),
            "chunk_index": int(row["chunk_index"]),
        }
        for rank, row in enumerate(payload.get("results", []), start=1)
    ]


def successful_request_record(
    *,
    phase: str,
    round_number: int,
    query_id: str,
    started_at: str,
    completed_at: str,
    payload: dict[str, Any],
    http_status: int,
    e2e_ms: float,
) -> dict[str, Any]:
    results = ranked_result_refs(payload)
    return {
        "phase": phase,
        "round": round_number,
        "query_id": query_id,
        "started_at": started_at,
        "completed_at": completed_at,
        "success": True,
        "http_status": int(http_status),
        "error_type": None,
        "request_id": str(payload["request_id"]),
        "requested_limit": int(payload["requested_limit"]),
        "applied_limit": int(payload["applied_limit"]),
        "returned_count": len(results),
        "embed_ms": float(payload["embed_ms"]),
        "vector_ms": float(payload["vector_ms"]),
        "format_ms": float(payload["format_ms"]),
        "server_total_ms": float(payload["total_ms"]),
        "e2e_ms": float(e2e_ms),
        "results": results,
    }


def failed_request_record(
    *,
    phase: str,
    round_number: int,
    query_id: str,
    started_at: str,
    completed_at: str,
    http_status: int | None,
    error_type: str,
    e2e_ms: float,
) -> dict[str, Any]:
    return {
        "phase": phase,
        "round": round_number,
        "query_id": query_id,
        "started_at": started_at,
        "completed_at": completed_at,
        "success": False,
        "http_status": http_status,
        "error_type": error_type,
        "request_id": None,
        "requested_limit": 20,
        "applied_limit": None,
        "returned_count": 0,
        "embed_ms": None,
        "vector_ms": None,
        "format_ms": None,
        "server_total_ms": None,
        "e2e_ms": float(e2e_ms),
        "results": [],
    }


def successful_ollama_observation(
    *, stage: str, observed_at: str, loaded_models: list[str]
) -> dict[str, Any]:
    return {
        "stage": stage,
        "observed_at": observed_at,
        "success": True,
        "error_type": None,
        "loaded_models": sorted(set(loaded_models)),
    }


def failed_ollama_observation(
    *, stage: str, observed_at: str, error_type: str
) -> dict[str, Any]:
    return {
        "stage": stage,
        "observed_at": observed_at,
        "success": False,
        "error_type": error_type,
        "loaded_models": [],
    }


def summarize_ollama_environment(observations: list[dict[str, Any]]) -> dict[str, Any]:
    failure_count = sum(not bool(row["success"]) for row in observations)
    other_model_observed = any(
        model != FIXED_MODEL_ID
        for row in observations
        if row["success"]
        for model in row["loaded_models"]
    )
    return {
        "observation_count": len(observations),
        "observation_failure_count": failure_count,
        "other_model_observed": other_model_observed,
        "performance_evaluable": failure_count == 0 and not other_model_observed,
        "observations": observations,
    }


def _nearest_rank(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    return ordered[ceil(percent * len(ordered)) - 1]


def _performance_from_measured(
    records: list[dict[str, Any]], *, environment_clean: bool
) -> dict[str, Any]:
    values = [float(row["e2e_ms"]) for row in records if row["success"]]
    failures = len(records) - len(values)
    within = sum(value <= 2000 for value in values)
    latency_pass = len(records) == 100 and len(values) == 100 and within >= 95
    return {
        "attempt_count": len(records),
        "success_count": len(values),
        "failure_count": failures,
        "within_2000ms": within,
        "latency_pass": latency_pass,
        "environment_clean": environment_clean,
        "pass": latency_pass and environment_clean,
        "p50_ms": _nearest_rank(values, 0.50) if values else None,
        "p95_ms": _nearest_rank(values, 0.95) if values else None,
        "p99_ms": _nearest_rank(values, 0.99) if values else None,
        "max_ms": max(values) if values else None,
        "percentile_method": "nearest-rank: sort ascending and select ceil(p*N), 1-based",
        "latency_population": "successful measured client-observed E2E requests only; failures counted separately",
    }


def aggregate_candidate(
    dataset: dict[str, Any],
    request_records: list[dict[str, Any]],
    ollama_environment: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    queries = validate_dataset(dataset, expected_kind="acceptance")
    gold_by_id = {
        item["id"]: {int(article_id) for article_id in item["gold_article_ids"]}
        for item in queries
    }
    warmup = [row for row in request_records if row["phase"] == "warmup"]
    measured = [row for row in request_records if row["phase"] == "measured"]
    first_round = {row["query_id"]: row for row in measured if row["round"] == 1}

    per_query: list[dict[str, Any]] = []
    hits = 0
    for item in queries:
        row = first_round[item["id"]]
        returned_articles = {
            int(result["article_id"]) for result in row["results"][:5]
        } if row["success"] else set()
        hit = bool(returned_articles.intersection(gold_by_id[item["id"]]))
        hits += int(hit)
        per_query.append({"id": item["id"], "top5_hit": hit})

    warmup_summary = {
        "attempt_count": len(warmup),
        "success_count": sum(bool(row["success"]) for row in warmup),
        "failure_count": sum(not bool(row["success"]) for row in warmup),
        "excluded_from_acceptance": True,
    }
    quality = {
        "top5_hits": hits,
        "query_count": len(queries),
        "pass": hits >= 18,
        "queries": per_query,
    }
    performance = _performance_from_measured(
        measured, environment_clean=bool(ollama_environment["performance_evaluable"])
    )
    return warmup_summary, quality, performance


def _integer(value: Any, label: str, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{label} is invalid")
    return value


def _number(value: Any, label: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{label} is invalid")
    return float(value)


def validate_ollama_environment(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != OLLAMA_ENVIRONMENT_FIELDS:
        raise ValueError("Ollama environment evidence is malformed")
    observations = value["observations"]
    if not isinstance(observations, list) or len(observations) != len(EXPECTED_OLLAMA_STAGES):
        raise ValueError("Ollama environment observations are incomplete")
    if [row.get("stage") for row in observations] != EXPECTED_OLLAMA_STAGES:
        raise ValueError("Ollama observation stages are incomplete or out of order")
    for row in observations:
        if not isinstance(row, dict) or set(row) != OLLAMA_OBSERVATION_FIELDS:
            raise ValueError("Ollama observation contains unexpected fields")
        datetime.fromisoformat(str(row["observed_at"]))
        if not isinstance(row["success"], bool):
            raise ValueError("Ollama observation success flag is invalid")
        if not isinstance(row["loaded_models"], list) or any(
            not isinstance(model, str) or not model for model in row["loaded_models"]
        ):
            raise ValueError("Ollama loaded model list is invalid")
        if row["loaded_models"] != sorted(set(row["loaded_models"])):
            raise ValueError("Ollama loaded model list is not canonical")
        if row["success"]:
            if row["error_type"] is not None:
                raise ValueError("successful Ollama observation carries an error")
        elif not isinstance(row["error_type"], str) or not row["error_type"]:
            raise ValueError("failed Ollama observation has no safe classification")

    expected = summarize_ollama_environment(observations)
    if value != expected:
        raise ValueError("Ollama environment aggregate cannot be reproduced")
    return value


def validate_request_records(
    records: Any, query_ids: list[str], expected_limit: int
) -> list[dict[str, Any]]:
    if not isinstance(records, list) or len(records) != 120:
        raise ValueError("candidate must retain exactly 120 request records")

    expected_keys = {
        ("warmup", 0, query_id) for query_id in query_ids
    } | {
        ("measured", round_number, query_id)
        for round_number in range(1, 6)
        for query_id in query_ids
    }
    actual_keys: set[tuple[str, int, str]] = set()
    successful_request_ids: set[str] = set()

    for row in records:
        if not isinstance(row, dict) or set(row) != REQUEST_FIELDS:
            raise ValueError("unsafe or malformed Phase 3 request record")
        phase = row["phase"]
        round_number = _integer(row["round"], "round")
        query_id = row["query_id"]
        if phase not in {"warmup", "measured"} or query_id not in query_ids:
            raise ValueError("request record phase/query is invalid")
        if (phase == "warmup" and round_number != 0) or (
            phase == "measured" and round_number not in range(1, 6)
        ):
            raise ValueError("request record round is invalid")
        key = (phase, round_number, query_id)
        if key in actual_keys:
            raise ValueError("duplicate Phase 3 request record")
        actual_keys.add(key)
        datetime.fromisoformat(str(row["started_at"]))
        datetime.fromisoformat(str(row["completed_at"]))
        if not isinstance(row["success"], bool):
            raise ValueError("request success flag is invalid")
        if row["requested_limit"] != 20:
            raise ValueError("caller request limit changed")
        _number(row["e2e_ms"], "e2e_ms")

        results = row["results"]
        if not isinstance(results, list):
            raise ValueError("request results are invalid")

        if row["success"]:
            if row["http_status"] != 200 or row["error_type"] is not None:
                raise ValueError("successful request status metadata is invalid")
            request_id = row["request_id"]
            if not isinstance(request_id, str) or not request_id or request_id in successful_request_ids:
                raise ValueError("successful request ID is missing or duplicated")
            successful_request_ids.add(request_id)
            if row["applied_limit"] != expected_limit:
                raise ValueError("ARBW applied limit changed")
            if row["returned_count"] != len(results) or len(results) > expected_limit:
                raise ValueError("returned result count is invalid")
            _number(row["embed_ms"], "embed_ms")
            _number(row["vector_ms"], "vector_ms")
            _number(row["format_ms"], "format_ms")
            _number(row["server_total_ms"], "server_total_ms")
            for expected_rank, result in enumerate(results, start=1):
                if not isinstance(result, dict) or set(result) != RESULT_FIELDS:
                    raise ValueError("unsafe or malformed ranked result reference")
                if result["rank"] != expected_rank:
                    raise ValueError("ranked result order is not contiguous")
                _integer(result["article_id"], "article_id", 1)
                _integer(result["chunk_index"], "chunk_index")
        else:
            if row["http_status"] is not None:
                _integer(row["http_status"], "http_status", 100)
            if not isinstance(row["error_type"], str) or not row["error_type"]:
                raise ValueError("failure classification is missing")
            if row["request_id"] is not None or row["applied_limit"] is not None:
                raise ValueError("failed request carries success-only metadata")
            if row["returned_count"] != 0 or results:
                raise ValueError("failed request carries results")
            if any(
                row[field] is not None
                for field in ("embed_ms", "vector_ms", "format_ms", "server_total_ms")
            ):
                raise ValueError("failed request carries success-only internal latency payload")

    if actual_keys != expected_keys:
        raise ValueError("request-level evidence does not cover the fixed acceptance population")
    return records


def validate_phase3_evidence(
    payload: dict[str, Any], dataset: dict[str, Any], expected_commit: str
) -> dict[str, Any]:
    top_fields = {
        "run_id", "target_git_commit", "config_id", "captured_at", "execution_command",
        "exit_code", "vm_state", "status", "dataset_version", "dataset_sha256",
        "published_article_count", "candidate_count", "result_limit", "candidates",
        "restore_status", "end_state_configuration",
    }
    candidate_fields = {
        "config_id", "result_limit", "dataset_version", "dataset_sha256",
        "warmup", "quality", "performance", "ollama_environment", "requests",
    }
    if set(payload) != top_fields:
        raise ValueError("unexpected Phase 3 evidence fields")
    queries = validate_dataset(dataset, expected_kind="acceptance")
    query_ids = [item["id"] for item in queries]
    if not SHA40.fullmatch(expected_commit) or payload["target_git_commit"] != expected_commit:
        raise ValueError("target commit mismatch")
    if payload["status"] != "ok" or payload["exit_code"] != 0:
        raise ValueError("Phase 3 run did not complete")
    if payload["config_id"] != "phase3-acceptance":
        raise ValueError("unexpected config_id")
    datetime.fromisoformat(payload["captured_at"])
    if payload["dataset_version"] != dataset["dataset_version"]:
        raise ValueError("dataset version mismatch")
    if payload["dataset_sha256"] != dataset["dataset_sha256"] or not SHA256.fullmatch(str(payload["dataset_sha256"])):
        raise ValueError("dataset SHA mismatch")
    _integer(payload["published_article_count"], "published_article_count", 1)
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
        if set(row) != candidate_fields:
            raise ValueError("unexpected candidate fields")
        if row["result_limit"] != 5:
            raise ValueError("candidate result limit changed")
        if row["dataset_version"] != payload["dataset_version"] or row["dataset_sha256"] != payload["dataset_sha256"]:
            raise ValueError("candidate dataset identity changed")
        environment = validate_ollama_environment(row["ollama_environment"])
        records = validate_request_records(row["requests"], query_ids, 5)
        warmup, quality, performance = aggregate_candidate(dataset, records, environment)
        if row["warmup"] != warmup:
            raise ValueError("warmup aggregate cannot be reproduced from request evidence")
        if row["quality"] != quality:
            raise ValueError("quality aggregate cannot be reproduced from ranked result evidence")
        if row["performance"] != performance:
            raise ValueError("performance aggregate cannot be reproduced from raw E2E evidence")
    return payload
