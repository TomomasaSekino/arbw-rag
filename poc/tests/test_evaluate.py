import json

import httpx
import pytest
import respx

from arbw_poc.dataset import compute_dataset_sha256, validate_dataset
from arbw_poc.evaluate import (
    EvaluationContext,
    evaluate,
    percentile_nearest_rank,
    summarize_performance,
)


TYPE_SEQUENCE = ["direct_term"] * 7 + ["paraphrase"] * 7 + ["multi_concept"] * 6


def approved_dataset(kind: str = "acceptance") -> dict:
    types = TYPE_SEQUENCE if kind == "acceptance" else ["direct_term"] * 2 + ["paraphrase"] * 2 + ["multi_concept"] * 2
    dataset = {
        "dataset_kind": kind,
        "dataset_version": "acceptance-v1" if kind == "acceptance" else "tuning-v1",
        "queries": [
            {
                "id": f"Q-{index:02d}",
                "type": query_type,
                "query": f"search text {index}",
                "gold_article_ids": [1],
                "gold_chunks": [
                    {"article_id": 1, "chunk_index": index, "chunk_sha256": "a" * 64}
                ],
                "rationale": f"reason {index}",
                "incorrect_boundary": f"boundary {index}",
                "author": "Codex",
            }
            for index, query_type in enumerate(types, 1)
        ],
    }
    dataset_hash = compute_dataset_sha256(dataset)
    dataset["dataset_sha256"] = dataset_hash
    dataset["approvals"] = {
        "independent_review": {
            "reviewer": "ChatGPT",
            "approved": True,
            "dataset_version": dataset["dataset_version"],
            "dataset_sha256": dataset_hash,
        },
        "human_approval": {
            "approver": "Human reviewer",
            "approved": True,
            "dataset_version": dataset["dataset_version"],
            "dataset_sha256": dataset_hash,
        },
    }
    return dataset


def context() -> EvaluationContext:
    return EvaluationContext(
        run_id="run-1",
        target_git_commit="a" * 40,
        config_id="chunk800-overlap0-limit5",
        execution_command="evaluate",
        vm_state={"aixiac": "stopped", "poc": "running_unchanged"},
    )


def resign(dataset: dict) -> None:
    dataset_hash = compute_dataset_sha256(dataset)
    dataset["dataset_sha256"] = dataset_hash
    for approval in dataset["approvals"].values():
        approval["dataset_version"] = dataset.get("dataset_version")
        approval["dataset_sha256"] = dataset_hash


def test_acceptance_dataset_contract_accepts_exact_signed_body() -> None:
    assert len(validate_dataset(approved_dataset(), "acceptance")) == 20


def test_tuning_and_acceptance_datasets_cannot_be_mixed() -> None:
    with pytest.raises(ValueError, match="dataset_kind=acceptance"):
        validate_dataset(approved_dataset("tuning"), "acceptance")
    assert len(validate_dataset(approved_dataset("tuning"), "tuning")) == 6


def test_dataset_rejects_wrong_type_counts_and_duplicate_ids() -> None:
    wrong_counts = approved_dataset()
    wrong_counts["queries"][0]["type"] = "paraphrase"
    resign(wrong_counts)
    with pytest.raises(ValueError, match="type counts"):
        validate_dataset(wrong_counts, "acceptance")

    duplicate = approved_dataset()
    duplicate["queries"][1]["id"] = duplicate["queries"][0]["id"]
    resign(duplicate)
    with pytest.raises(ValueError, match="IDs must be unique"):
        validate_dataset(duplicate, "acceptance")


@pytest.mark.parametrize(
    "field",
    ["query", "gold_article_ids", "gold_chunks", "rationale", "incorrect_boundary", "author"],
)
def test_dataset_rejects_missing_required_query_fields(field: str) -> None:
    dataset = approved_dataset()
    del dataset["queries"][0][field]
    resign(dataset)
    with pytest.raises(ValueError, match="required fields missing"):
        validate_dataset(dataset, "acceptance")


def test_dataset_rejects_hash_mismatch_after_gold_change() -> None:
    dataset = approved_dataset()
    dataset["queries"][0]["gold_article_ids"] = [2]
    dataset["queries"][0]["gold_chunks"][0]["article_id"] = 2
    with pytest.raises(ValueError, match="does not match"):
        validate_dataset(dataset, "acceptance")


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda data: data.pop("dataset_version"), "dataset_version"),
        (lambda data: data["queries"][0].__setitem__("query", ""), "query body"),
        (lambda data: data["queries"][0].__setitem__("gold_article_ids", []), "gold_article_ids"),
        (lambda data: data["queries"][0]["gold_chunks"][0].pop("chunk_sha256"), "gold chunk"),
    ],
)
def test_dataset_rejects_empty_or_incomplete_contract(mutation, message: str) -> None:
    dataset = approved_dataset()
    mutation(dataset)
    resign(dataset)
    with pytest.raises(ValueError, match=message):
        validate_dataset(dataset, "acceptance")


def test_dataset_requires_named_independent_reviewer_and_final_approver() -> None:
    dataset = approved_dataset()
    dataset["approvals"]["independent_review"]["reviewer"] = ""
    with pytest.raises(ValueError, match="reviewer"):
        validate_dataset(dataset, "acceptance")
    dataset = approved_dataset()
    dataset["approvals"]["human_approval"]["approver"] = ""
    with pytest.raises(ValueError, match="approver"):
        validate_dataset(dataset, "acceptance")
    dataset = approved_dataset()
    dataset["queries"][0]["author"] = "ChatGPT"
    resign(dataset)
    with pytest.raises(ValueError, match="must be distinct"):
        validate_dataset(dataset, "acceptance")


def test_dataset_rejects_approval_version_or_hash_mismatch() -> None:
    wrong_version = approved_dataset()
    wrong_version["approvals"]["independent_review"]["dataset_version"] = "other"
    with pytest.raises(ValueError, match="same dataset version and SHA-256"):
        validate_dataset(wrong_version, "acceptance")

    wrong_hash = approved_dataset()
    wrong_hash["approvals"]["human_approval"]["dataset_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="same dataset version and SHA-256"):
        validate_dataset(wrong_hash, "acceptance")


def test_nearest_rank_percentile_boundaries() -> None:
    values = [float(value) for value in range(1, 101)]
    assert percentile_nearest_rank(values, 0.50) == 50
    assert percentile_nearest_rank(values, 0.95) == 95
    assert percentile_nearest_rank(values, 0.99) == 99
    with pytest.raises(ValueError):
        percentile_nearest_rank([], 0.95)


def test_performance_boundary_and_failure_population() -> None:
    passing = summarize_performance([2000.0] * 95 + [2000.001] * 5)
    assert passing["within_2000ms"] == 95
    assert passing["pass"] is True
    mixed = summarize_performance([2000.0] * 95 + [2000.001] * 4 + [None])
    assert mixed["success_count"] == 99
    assert mixed["failure_count"] == 1
    assert mixed["pass"] is False


@pytest.mark.asyncio
@respx.mock
async def test_warmup_is_excluded_and_all_limits_use_same_population() -> None:
    route = respx.post("http://127.0.0.1:18080/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "request_id": "server-request",
                "requested_limit": 20,
                "applied_limit": 5,
                "results": [
                    {
                        "article_id": 1,
                        "source_url": "https://example.invalid/1",
                        "title": "title",
                        "modified_at": "2026-09-01T00:00:00Z",
                        "chunk_index": 0,
                    }
                ],
                "embed_ms": 10.0,
                "vector_ms": 1.0,
                "total_ms": 20.0,
            },
        )
    )
    dataset = approved_dataset()
    result = await evaluate(dataset, "http://127.0.0.1:18080", context(), 5)
    assert route.call_count == 120
    assert result["dataset_sha256"] == dataset["dataset_sha256"]
    assert result["warmup"]["attempt_count"] == 20
    assert result["warmup"]["excluded_from_acceptance"] is True
    assert result["performance"]["attempt_count"] == 100
    assert result["result_limit_comparison"]["measured_attempt_count"] == 100
    for call in route.calls:
        assert json.loads(call.request.content)["limit"] == 20
