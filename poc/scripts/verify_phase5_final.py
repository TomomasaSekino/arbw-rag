from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from arbw_poc.dataset import validate_dataset
from arbw_poc.phase2_runner import ARTICLE_BUDGET_MS
from arbw_poc.phase3_evidence import aggregate_candidate, summarize_ollama_environment, validate_request_records
from arbw_poc.phase4_common import (
    PHASE4_CONFIG,
    PHASE4_RESULT_LIMIT,
    ceil_to,
    choose_if03_retry,
    floor_to,
    latency_summary,
    retry_summary,
)
from verify_phase4_external_calls import assert_no_prohibited_keys, verify_if03, verify_if05


def fail(message: str) -> None:
    raise ValueError(message)


def close(a: float, b: float) -> bool:
    return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=0.001)


def verify(evidence: dict, dataset: dict, expected_commit: str) -> None:
    queries = validate_dataset(dataset, expected_kind="acceptance")
    query_ids = [row["id"] for row in queries]
    assert_no_prohibited_keys(evidence)

    if evidence.get("status") != "ok" or evidence.get("exit_code") != 0:
        fail("Phase 5 evidence is not a successful run")
    if evidence.get("target_git_commit") != expected_commit:
        fail("target commit mismatch")
    if evidence.get("config_id") != "phase5-final":
        fail("Phase 5 config ID mismatch")
    if evidence.get("dataset_version") != dataset.get("dataset_version"):
        fail("dataset version mismatch")
    if evidence.get("dataset_sha256") != dataset.get("dataset_sha256"):
        fail("dataset SHA mismatch")
    if evidence.get("selected_chunk_configuration") != PHASE4_CONFIG.config_id:
        fail("selected chunk configuration mismatch")
    if evidence.get("result_limit") != PHASE4_RESULT_LIMIT:
        fail("result limit mismatch")
    if evidence.get("restore_status") != "restored":
        fail("runtime restore was not verified")
    if evidence.get("formal_evaluable") is not True:
        fail("Phase 5 shared Ollama environment is not formally evaluable")

    environment = evidence.get("ollama_environment")
    if not isinstance(environment, dict):
        fail("Ollama environment is missing")
    observations = environment.get("observations")
    if not isinstance(observations, list) or len(observations) != 14:
        fail("Phase 5 must retain 14 Ollama observations")
    if environment != summarize_ollama_environment(observations):
        fail("Ollama environment aggregate cannot be reproduced")
    if environment.get("performance_evaluable") is not True:
        fail("Ollama workload gate failed")

    search = evidence["search"]
    records = validate_request_records(search["requests"], query_ids, PHASE4_RESULT_LIMIT)
    search_env = search["ollama_environment"]
    if search_env != summarize_ollama_environment(search_env["observations"]):
        fail("search Ollama environment cannot be reproduced")
    warmup, quality, performance = aggregate_candidate(dataset, records, search_env)
    if search["warmup"] != warmup:
        fail("warmup aggregate mismatch")
    if search["quality"] != quality:
        fail("quality aggregate mismatch")
    if search["performance"] != performance:
        fail("performance aggregate mismatch")

    measured = [row for row in records if row["phase"] == "measured"]
    successful = [row for row in measured if row["success"] is True]
    if len(measured) != 100 or len(successful) != 100:
        fail("Phase 5 requires 100 successful measured search requests")

    if05 = search["if05"]
    expected_embed = latency_summary([float(row["embed_ms"]) for row in successful])
    expected_e2e = latency_summary([float(row["e2e_ms"]) for row in successful])
    expected_non = latency_summary(
        [max(0.0, float(row["e2e_ms"]) - float(row["embed_ms"])) for row in successful]
    )
    if if05["embed_latency"] != expected_embed:
        fail("IF-05 embed latency mismatch")
    if if05["client_e2e_latency"] != expected_e2e:
        fail("IF-05 client E2E latency mismatch")
    if if05["non_if05_e2e_latency"] != expected_non:
        fail("IF-05 non-IF05 E2E latency mismatch")

    index = evidence["index"]
    articles = index["articles"]
    if len(articles) != evidence.get("corpus_article_count"):
        fail("article measurement count mismatch")
    if not articles:
        fail("Phase 5 article measurement is empty")
    if index.get("request_count") != sum(int(row["embedding_count"]) for row in articles):
        fail("IF-03 request count cannot be reproduced from articles")
    if index.get("success_count") != index.get("request_count") or index.get("failure_count") != 0:
        fail("IF-03 normal measurement contains failures")
    max_article = max(float(row["total_ms"]) for row in articles)
    if not close(index.get("max_article_total_ms"), max_article):
        fail("max article timing mismatch")
    perf03 = all(float(row["total_ms"]) <= ARTICLE_BUDGET_MS for row in articles)
    if index.get("nfr_perf03_pass") is not perf03:
        fail("NFR-PERF-03 result mismatch")

    if03_timeout = ceil_to(float(index["latency"]["p99_ms"]), 100)
    if05_candidate = ceil_to(float(if05["embed_latency"]["p99_ms"]), 10)
    if05_upper = floor_to(max(0.0, 2000.0 - float(if05["non_if05_e2e_latency"]["p95_ms"])), 10)
    if05_viable = if05_candidate > 0 and if05_candidate <= if05_upper

    faults = evidence["faults"]
    selected_retry, retry_evaluation = choose_if03_retry(
        retry_summary(faults["if03_transient"]), max_article, if03_timeout
    )
    if faults["if03_retry_summary"] != retry_evaluation:
        fail("IF-03 retry summary mismatch")

    phase4_shape = {
        "corpus_article_count": evidence["corpus_article_count"],
        "if03": {
            "normal": {
                "request_count": index["request_count"],
                "success_count": index["success_count"],
                "failure_count": index["failure_count"],
                "latency": index["latency"],
                "requests": [
                    row for row in _if03_request_records(evidence)
                ],
                "articles": articles,
                "max_article_total_ms": index["max_article_total_ms"],
            },
            "fault_injection": {
                "records": faults["if03_transient"],
                "non_retryable_records": faults["if03_nonretryable"],
                "retry_summary": retry_evaluation,
            },
            "decision": {
                "observed_timeout_candidate_ms": if03_timeout,
                "timeout_candidate_ms": if03_timeout,
                "article_budget_ms": ARTICLE_BUDGET_MS,
                "observed_retry_candidate": selected_retry,
                "retry_candidate": selected_retry,
            },
        },
        "if05": {
            "normal": {
                "attempt_count": 100,
                "success_count": 100,
                "failure_count": 0,
                "requests": [
                    {
                        "round": row["round"],
                        "query_id": row["query_id"],
                        "success": True,
                        "client_e2e_ms": row["e2e_ms"],
                        "embed_ms": row["embed_ms"],
                        "non_if05_e2e_ms": max(0.0, float(row["e2e_ms"]) - float(row["embed_ms"])),
                    }
                    for row in successful
                ],
                "embed_latency": if05["embed_latency"],
                "non_if05_e2e_latency": if05["non_if05_e2e_latency"],
                "client_e2e_latency": if05["client_e2e_latency"],
            },
            "fault_injection": {"records": faults["if05"]},
            "decision": {
                "retry_count": 0,
                "observed_timeout_p99_candidate_ms": if05_candidate,
                "timeout_upper_bound_ms": if05_upper,
                "viable": if05_viable,
                "timeout_candidate_ms": if05_candidate if if05_viable else None,
            },
        },
    }
    verify_if03(phase4_shape)
    verify_if05(phase4_shape)

    nopen = evidence["nopen02_partial"]
    if nopen.get("if03_timeout_ms") != if03_timeout:
        fail("NOPEN-02 IF-03 timeout mismatch")
    if nopen.get("if03_retry") != selected_retry:
        fail("NOPEN-02 IF-03 retry mismatch")
    if nopen.get("if05_timeout_ms") != (if05_candidate if if05_viable else None):
        fail("NOPEN-02 IF-05 timeout mismatch")
    if nopen.get("if05_timeout_upper_bound_ms") != if05_upper:
        fail("NOPEN-02 IF-05 upper bound mismatch")
    if nopen.get("if05_retry") != 0 or nopen.get("remaining_open") is not True:
        fail("NOPEN-02 remaining-open contract mismatch")

    decision = evidence["decision"]
    quality_pass = bool(quality["pass"])
    performance_pass = bool(performance["pass"])
    if decision.get("nfr_qlt_01_pass") is not quality_pass:
        fail("NFR-QLT-01 final decision mismatch")
    if decision.get("nfr_perf_01_pass") is not performance_pass:
        fail("NFR-PERF-01 final decision mismatch")
    if decision.get("nfr_perf_03_pass") is not perf03:
        fail("NFR-PERF-03 final decision mismatch")

    d1_pass = quality_pass and performance_pass and perf03
    d1 = decision["dopen_01"]
    if d1.get("classification") != ("adopted" if d1_pass else "rejected"):
        fail("DOPEN-01 classification mismatch")
    if d1.get("value") != (PHASE4_CONFIG.config_id if d1_pass else None):
        fail("DOPEN-01 value mismatch")
    if d1.get("capacity_basis") != "Phase 2 accepted 1000-article projection":
        fail("DOPEN-01 capacity basis mismatch")

    d2_pass = quality_pass and performance_pass
    d2 = decision["dopen_02"]
    if d2.get("classification") != ("adopted" if d2_pass else "rejected"):
        fail("DOPEN-02 classification mismatch")
    if d2.get("value") != (PHASE4_RESULT_LIMIT if d2_pass else None):
        fail("DOPEN-02 value mismatch")


def _if03_request_records(evidence: dict) -> list[dict]:
    # verify_if03 needs per-call latency records. Phase 5 stores the original
    # safe records only through the aggregate index section, so reproduce one
    # record per embedding from article timings is impossible. The runner must
    # retain them under index.requests.
    records = evidence["index"].get("requests")
    if not isinstance(records, list):
        fail("Phase 5 index request evidence is missing")
    return records


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    verify(evidence, dataset, args.expected_commit)
    print("PHASE5_FINAL_EVIDENCE=verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
