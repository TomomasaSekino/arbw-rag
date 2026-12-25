from __future__ import annotations

import argparse
import json
from pathlib import Path


def fail(message: str) -> None:
    raise ValueError(message)


def require_dict(value: object, name: str) -> dict:
    if not isinstance(value, dict):
        fail(f"{name} is missing or invalid")
    return value


def build_safe_summary(evidence: dict, expected_run_id: str, expected_commit: str) -> dict:
    if evidence.get("run_id") != expected_run_id:
        fail("run_id mismatch")
    if evidence.get("target_git_commit") != expected_commit:
        fail("target commit mismatch")
    if evidence.get("status") != "ok" or evidence.get("exit_code") != 0:
        fail("Phase 5 evidence is not successful")
    if evidence.get("restore_status") != "restored":
        fail("runtime restore was not successful")
    if evidence.get("formal_evaluable") is not True:
        fail("Phase 5 evidence is not formally evaluable")

    search = require_dict(evidence.get("search"), "search")
    quality = require_dict(search.get("quality"), "search.quality")
    performance = require_dict(search.get("performance"), "search.performance")
    if05 = require_dict(search.get("if05"), "search.if05")
    index = require_dict(evidence.get("index"), "index")
    decision = require_dict(evidence.get("decision"), "decision")
    dopen01 = require_dict(decision.get("dopen_01"), "decision.dopen_01")
    dopen02 = require_dict(decision.get("dopen_02"), "decision.dopen_02")
    nopen = require_dict(evidence.get("nopen02_partial"), "nopen02_partial")

    return {
        "run_id": evidence["run_id"],
        "target_git_commit": evidence["target_git_commit"],
        "corpus_article_count": evidence.get("corpus_article_count"),
        "selected_chunk_configuration": evidence.get("selected_chunk_configuration"),
        "result_limit": evidence.get("result_limit"),
        "formal_evaluable": evidence.get("formal_evaluable"),
        "restore_status": evidence.get("restore_status"),
        "index": {
            "request_count": index.get("request_count"),
            "success_count": index.get("success_count"),
            "failure_count": index.get("failure_count"),
            "latency": index.get("latency"),
            "max_article_total_ms": index.get("max_article_total_ms"),
            "nfr_perf03_pass": index.get("nfr_perf03_pass"),
        },
        "search": {
            "top5_hits": quality.get("top5_hits"),
            "quality_pass": quality.get("pass"),
            "success_count": performance.get("success_count"),
            "failure_count": performance.get("failure_count"),
            "p95_ms": performance.get("p95_ms"),
            "performance_pass": performance.get("pass"),
            "if05": {
                "embed_latency": if05.get("embed_latency"),
                "non_if05_e2e_latency": if05.get("non_if05_e2e_latency"),
                "client_e2e_latency": if05.get("client_e2e_latency"),
            },
        },
        "decision": {
            "nfr_qlt_01_pass": decision.get("nfr_qlt_01_pass"),
            "nfr_perf_01_pass": decision.get("nfr_perf_01_pass"),
            "nfr_perf_03_pass": decision.get("nfr_perf_03_pass"),
            "dopen_01": {
                "classification": dopen01.get("classification"),
                "value": dopen01.get("value"),
                "capacity_basis": dopen01.get("capacity_basis"),
            },
            "dopen_02": {
                "classification": dopen02.get("classification"),
                "value": dopen02.get("value"),
            },
        },
        "nopen02_partial": {
            "if03_timeout_ms": nopen.get("if03_timeout_ms"),
            "if03_retry": nopen.get("if03_retry"),
            "if05_timeout_ms": nopen.get("if05_timeout_ms"),
            "if05_timeout_upper_bound_ms": nopen.get("if05_timeout_upper_bound_ms"),
            "if05_retry": nopen.get("if05_retry"),
            "remaining_open": nopen.get("remaining_open"),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--expected-run-id", required=True)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()

    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    summary = build_safe_summary(evidence, args.expected_run_id, args.expected_commit)
    print("PHASE5_SAFE_SUMMARY=" + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
