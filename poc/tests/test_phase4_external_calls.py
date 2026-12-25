import httpx
import pytest

from arbw_poc.phase4_common import (
    RecordingEmbeddingClient,
    ceil_to,
    choose_if03_retry,
    floor_to,
    retry_summary,
)
from arbw_poc.phase4_external_calls import (
    IF05NormalMeasurementError,
    Phase4RunError,
    STAGE_IF05_NORMAL,
    _failure_diagnostics,
    _safe_article_measurements,
)
from arbw_poc.phase4_faults import (
    run_if03_nonretry_faults,
    run_if03_retry_faults,
    run_if05_faults,
)


def test_phase4_rounding_rules() -> None:
    assert ceil_to(248.001, 10) == 250
    assert ceil_to(250.0, 10) == 250
    assert ceil_to(248.001, 100) == 300
    assert floor_to(1751.999, 10) == 1750
    assert floor_to(1750.0, 10) == 1750


def test_phase4_safe_article_measurements_retain_article_identity() -> None:
    rows = [
        {
            "article_id": 358,
            "chunk_count": 8,
            "embedding_count": 8,
            "embedding_total_ms": 100.0,
            "repository_write_ms": 5.0,
            "total_ms": 110.0,
            "within_article_budget": True,
            "model_id": "must-not-leak",
        }
    ]
    assert _safe_article_measurements(rows) == [
        {
            "article_id": 358,
            "chunk_count": 8,
            "embedding_count": 8,
            "embedding_total_ms": 100.0,
            "repository_write_ms": 5.0,
            "total_ms": 110.0,
            "within_article_budget": True,
        }
    ]


def test_phase4_run_error_preserves_stage_cause_and_restore_status() -> None:
    cause = httpx.ReadTimeout("synthetic")
    error = Phase4RunError(STAGE_IF05_NORMAL, cause, "restored")
    assert error.stage == STAGE_IF05_NORMAL
    assert error.cause is cause
    assert error.restore_status == "restored"


def test_if05_failure_diagnostics_retain_safe_request_records() -> None:
    records = [
        {
            "round": 1,
            "query_id": "Q01",
            "success": False,
            "http_status": None,
            "error_type": "ReadTimeout",
            "client_e2e_ms": 30000.0,
        }
    ]
    cause = IF05NormalMeasurementError(
        records,
        [{"stage": "phase4_before_round_1", "success": True, "loaded_models": []}],
        warmup_success=20,
        warmup_failure=0,
    )
    recorder = RecordingEmbeddingClient(object())  # type: ignore[arg-type]
    diagnostics = _failure_diagnostics(
        STAGE_IF05_NORMAL,
        cause,
        recorder,
        [],
    )
    failure = diagnostics["if05_failure"]
    assert failure["attempt_count"] == 1
    assert failure["success_count"] == 0
    assert failure["failure_count"] == 1
    assert failure["requests"] == records
    assert "query" not in failure["requests"][0]


@pytest.mark.asyncio
async def test_if05_fault_matrix_enforces_ierr07_no_vector_no_retry() -> None:
    records = await run_if05_faults()
    assert len(records) == 21
    for row in records:
        assert row["http_status"] == 503
        assert row["ierr07"] is True
        assert row["vector_search_executed"] is False
        assert row["data_changed"] is False
        if row["case"] == "generation_condition_mismatch":
            assert row["embedding_post_attempts"] == 0
        else:
            assert row["embedding_post_attempts"] == 1


@pytest.mark.asyncio
async def test_if03_transient_retry_matrix_and_selection() -> None:
    records = await run_if03_retry_faults()
    assert len(records) == 36
    for row in records:
        assert row["partial_commit"] is False
        if row["retry_count"] == 0:
            assert row["success"] is False
            assert row["repository_replace_calls"] == 0
        else:
            assert row["success"] is True
            assert row["repository_replace_calls"] == 1

    summary = retry_summary(records)
    assert [row["recovery_rate"] for row in summary] == [0.0, 1.0, 1.0]
    selected, evaluated = choose_if03_retry(
        summary,
        max_normal_article_total_ms=10_000.0,
        timeout_candidate_ms=1_000,
    )
    assert selected == 1
    assert evaluated[1]["within_article_budget"] is True
    assert evaluated[1]["improves_recovery"] is True


@pytest.mark.asyncio
async def test_if03_nonretryable_failures_are_never_retried() -> None:
    records = await run_if03_nonretry_faults()
    assert len(records) == 12
    for row in records:
        assert row["success"] is False
        assert row["total_attempt_count"] == 1
        assert row["repository_replace_calls"] == 0
        assert row["partial_commit"] is False
        if row["fault_case"] == "generation_condition_mismatch":
            assert row["embedding_post_attempts"] == 0
        else:
            assert row["embedding_post_attempts"] == 1
