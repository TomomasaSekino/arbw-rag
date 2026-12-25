from __future__ import annotations

import pytest

from scripts.report_phase5_safe_summary import build_safe_summary

pytestmark = pytest.mark.repository_only


def sample_evidence() -> dict:
    return {
        "run_id": "p5-34783842191-1",
        "target_git_commit": "7fc75975b22908c1cb249a72281b1d2056c117f0",
        "status": "ok",
        "exit_code": 0,
        "restore_status": "restored",
        "formal_evaluable": True,
        "corpus_article_count": 69,
        "selected_chunk_configuration": "chunk700-overlap0",
        "result_limit": 5,
        "index": {
            "request_count": 1188,
            "success_count": 1188,
            "failure_count": 0,
            "latency": {"p50_ms": 1.0, "p95_ms": 2.0, "p99_ms": 3.0, "max_ms": 4.0},
            "max_article_total_ms": 50000.0,
            "nfr_perf03_pass": False,
            "requests": [{"forbidden_detail": "must-not-leak"}],
        },
        "search": {
            "quality": {"top5_hits": 18, "pass": True},
            "performance": {"success_count": 100, "failure_count": 0, "p95_ms": 250.0, "pass": True},
            "if05": {
                "embed_latency": {"p99_ms": 210.0},
                "non_if05_e2e_latency": {"p95_ms": 60.0},
                "client_e2e_latency": {"p95_ms": 250.0},
            },
            "requests": [{"query_text": "must-not-leak"}],
        },
        "decision": {
            "nfr_qlt_01_pass": True,
            "nfr_perf_01_pass": True,
            "nfr_perf_03_pass": False,
            "dopen_01": {
                "classification": "rejected",
                "value": None,
                "capacity_basis": "Phase 2 accepted 1000-article projection",
            },
            "dopen_02": {"classification": "adopted", "value": 5},
        },
        "nopen02_partial": {
            "if03_timeout_ms": 2000,
            "if03_retry": None,
            "if05_timeout_ms": 220,
            "if05_timeout_upper_bound_ms": 1940,
            "if05_retry": 0,
            "remaining_open": True,
        },
        "secret": "must-not-leak",
    }


def test_safe_summary_exposes_only_approved_aggregates() -> None:
    evidence = sample_evidence()
    summary = build_safe_summary(
        evidence,
        "p5-34783842191-1",
        "7fc75975b22908c1cb249a72281b1d2056c117f0",
    )
    rendered = repr(summary)
    assert "must-not-leak" not in rendered
    assert summary["search"]["top5_hits"] == 18
    assert summary["decision"]["dopen_02"] == {"classification": "adopted", "value": 5}
    assert summary["nopen02_partial"]["remaining_open"] is True


def test_safe_summary_rejects_wrong_run_or_nonformal_evidence() -> None:
    evidence = sample_evidence()
    with pytest.raises(ValueError, match="run_id mismatch"):
        build_safe_summary(evidence, "p5-other", evidence["target_git_commit"])
    evidence["formal_evaluable"] = False
    with pytest.raises(ValueError, match="not formally evaluable"):
        build_safe_summary(evidence, evidence["run_id"], evidence["target_git_commit"])
