import json
from pathlib import Path

import pytest

from arbw_poc.generation import FIXED_MODEL_ID
from arbw_poc.phase3_evidence import (
    EXPECTED_OLLAMA_STAGES,
    aggregate_candidate,
    failed_ollama_observation,
    successful_ollama_observation,
    successful_request_record,
    summarize_ollama_environment,
    validate_phase3_evidence,
)


ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = ROOT / "docs" / "poc" / "query-gold" / "acceptance.json"
pytestmark = pytest.mark.repository_only


def dataset() -> dict:
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def records(prefix: str) -> list[dict]:
    data = dataset()
    rows = []
    counter = 0
    for phase, round_numbers in (("warmup", [0]), ("measured", range(1, 6))):
        for round_number in round_numbers:
            for item in data["queries"]:
                counter += 1
                article_id = int(item["gold_article_ids"][0])
                payload = {
                    "request_id": f"{prefix}-{counter}",
                    "requested_limit": 20,
                    "applied_limit": 5,
                    "results": [{"article_id": article_id, "chunk_index": 99}],
                    "embed_ms": 10.0,
                    "vector_ms": 2.0,
                    "format_ms": 0.5,
                    "total_ms": 20.0 + counter / 1000,
                }
                rows.append(
                    successful_request_record(
                        phase=phase,
                        round_number=round_number,
                        query_id=item["id"],
                        started_at="2026-09-12T00:00:00+00:00",
                        completed_at="2026-09-12T00:00:01+00:00",
                        payload=payload,
                        http_status=200,
                        e2e_ms=25.0 + counter / 1000,
                    )
                )
    return rows


def clean_environment() -> dict:
    observations = [
        successful_ollama_observation(
            stage=stage,
            observed_at="2026-09-12T00:00:00+00:00",
            loaded_models=[FIXED_MODEL_ID],
        )
        for stage in EXPECTED_OLLAMA_STAGES
    ]
    return summarize_ollama_environment(observations)


def candidate(config_id: str, prefix: str) -> dict:
    data = dataset()
    raw = records(prefix)
    environment = clean_environment()
    warmup, quality, performance = aggregate_candidate(data, raw, environment)
    return {
        "config_id": config_id,
        "result_limit": 5,
        "dataset_version": data["dataset_version"],
        "dataset_sha256": data["dataset_sha256"],
        "warmup": warmup,
        "quality": quality,
        "performance": performance,
        "ollama_environment": environment,
        "requests": raw,
    }


def evidence() -> dict:
    data = dataset()
    return {
        "run_id": "p3-test",
        "target_git_commit": "a" * 40,
        "config_id": "phase3-acceptance",
        "captured_at": "2026-09-12T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.phase3_acceptance",
        "exit_code": 0,
        "vm_state": {
            "aixiac": "stopped",
            "arbw-poc": "running",
            "poc": "running_unchanged",
        },
        "status": "ok",
        "dataset_version": data["dataset_version"],
        "dataset_sha256": data["dataset_sha256"],
        "published_article_count": 70,
        "candidate_count": 2,
        "result_limit": 5,
        "candidates": [
            candidate("chunk700-overlap0", "o0"),
            candidate("chunk700-overlap100", "o100"),
        ],
        "restore_status": "restored",
        "end_state_configuration": "chunk800-overlap0",
    }


def test_request_evidence_retains_safe_ranked_results_and_raw_latency() -> None:
    row = records("safe")[0]
    assert set(row) == {
        "phase", "round", "query_id", "started_at", "completed_at", "success",
        "http_status", "error_type", "request_id", "requested_limit", "applied_limit",
        "returned_count", "embed_ms", "vector_ms", "format_ms", "server_total_ms",
        "e2e_ms", "results",
    }
    assert row["results"] == [{
        "rank": 1,
        "article_id": dataset()["queries"][0]["gold_article_ids"][0],
        "chunk_index": 99,
    }]
    assert row["format_ms"] == 0.5
    assert row["server_total_ms"] > row["embed_ms"]
    assert row["e2e_ms"] > row["server_total_ms"]
    assert "query" not in row
    assert "title" not in row
    assert "source_url" not in row
    assert "vector" not in row


def test_verifier_reaggregates_complete_request_evidence() -> None:
    payload = validate_phase3_evidence(evidence(), dataset(), "a" * 40)
    assert [row["quality"]["top5_hits"] for row in payload["candidates"]] == [20, 20]
    assert all(len(row["requests"]) == 120 for row in payload["candidates"])
    assert all(row["performance"]["environment_clean"] for row in payload["candidates"])


def test_performance_is_reaggregated_from_client_observed_e2e() -> None:
    raw = records("e2e")
    measured = [row for row in raw if row["phase"] == "measured"]
    measured[0]["server_total_ms"] = 10.0
    measured[0]["e2e_ms"] = 2500.0
    _warmup, _quality, performance = aggregate_candidate(dataset(), raw, clean_environment())
    assert performance["within_2000ms"] == 99
    assert performance["max_ms"] == 2500.0
    assert performance["latency_pass"] is True


def test_other_loaded_ollama_model_blocks_formal_performance_pass() -> None:
    observations = [
        successful_ollama_observation(
            stage=stage,
            observed_at="2026-09-12T00:00:00+00:00",
            loaded_models=[FIXED_MODEL_ID, "other-model:tag"] if stage == "before_round_3" else [FIXED_MODEL_ID],
        )
        for stage in EXPECTED_OLLAMA_STAGES
    ]
    environment = summarize_ollama_environment(observations)
    _warmup, quality, performance = aggregate_candidate(dataset(), records("loaded"), environment)
    assert quality["pass"] is True
    assert environment["other_model_observed"] is True
    assert environment["performance_evaluable"] is False
    assert performance["latency_pass"] is True
    assert performance["environment_clean"] is False
    assert performance["pass"] is False


def test_failed_ollama_observation_blocks_formal_performance_pass() -> None:
    observations = [
        failed_ollama_observation(
            stage=stage,
            observed_at="2026-09-12T00:00:00+00:00",
            error_type="ConnectError",
        ) if stage == "after_round_2" else successful_ollama_observation(
            stage=stage,
            observed_at="2026-09-12T00:00:00+00:00",
            loaded_models=[FIXED_MODEL_ID],
        )
        for stage in EXPECTED_OLLAMA_STAGES
    ]
    environment = summarize_ollama_environment(observations)
    _warmup, _quality, performance = aggregate_candidate(dataset(), records("obsfail"), environment)
    assert environment["observation_failure_count"] == 1
    assert environment["performance_evaluable"] is False
    assert performance["pass"] is False


def test_verifier_rejects_aggregate_that_does_not_match_raw_results() -> None:
    payload = evidence()
    payload["candidates"][0]["quality"]["top5_hits"] = 19
    with pytest.raises(ValueError, match="quality aggregate"):
        validate_phase3_evidence(payload, dataset(), "a" * 40)


def test_verifier_rejects_missing_raw_request_record() -> None:
    payload = evidence()
    payload["candidates"][0]["requests"].pop()
    with pytest.raises(ValueError, match="120 request records"):
        validate_phase3_evidence(payload, dataset(), "a" * 40)


def test_verifier_rejects_unapproved_extra_content_in_request_record() -> None:
    payload = evidence()
    payload["candidates"][0]["requests"][0]["query"] = "must not be retained"
    with pytest.raises(ValueError, match="unsafe or malformed"):
        validate_phase3_evidence(payload, dataset(), "a" * 40)


def test_verifier_rejects_tampered_latency_aggregate() -> None:
    payload = evidence()
    payload["candidates"][0]["performance"]["p95_ms"] = 999.0
    with pytest.raises(ValueError, match="performance aggregate"):
        validate_phase3_evidence(payload, dataset(), "a" * 40)


def test_verifier_rejects_tampered_ranked_result() -> None:
    payload = evidence()
    payload["candidates"][0]["requests"][20]["results"][0]["rank"] = 2
    with pytest.raises(ValueError, match="ranked result order"):
        validate_phase3_evidence(payload, dataset(), "a" * 40)


def test_verifier_rejects_tampered_ollama_environment_aggregate() -> None:
    payload = evidence()
    payload["candidates"][0]["ollama_environment"]["performance_evaluable"] = False
    with pytest.raises(ValueError, match="Ollama environment aggregate"):
        validate_phase3_evidence(payload, dataset(), "a" * 40)
