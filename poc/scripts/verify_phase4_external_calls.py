from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from arbw_poc.dataset import validate_dataset
from arbw_poc.phase2_runner import ARTICLE_BUDGET_MS
from arbw_poc.phase4_common import (
    PHASE4_CONFIG,
    PHASE4_RESULT_LIMIT,
    ceil_to,
    choose_if03_retry,
    floor_to,
    latency_summary,
    retry_summary,
)


PROHIBITED_KEYS = {
    "query",
    "query_text",
    "article_text",
    "chunk_text",
    "content",
    "raw_html",
    "normalized_content",
    "source_url",
    "title",
    "vector",
    "vectors",
    "embedding_url",
    "endpoint",
    "model_revision",
    "digest",
    "authorization",
    "credentials",
    "secret",
    "database_dsn",
    "dsn",
}
IF05_CASES = {
    "timeout",
    "connect_failure",
    "http_429",
    "http_5xx",
    "invalid_json",
    "dimension_mismatch",
    "generation_condition_mismatch",
}
IF03_TRANSIENT_CASES = {"timeout", "connect_failure", "http_429", "http_5xx"}
IF03_NONRETRY_CASES = {
    "http_400",
    "invalid_json",
    "dimension_mismatch",
    "generation_condition_mismatch",
}


def fail(message: str) -> None:
    raise ValueError(message)


def close(a: float, b: float) -> bool:
    return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=0.001)


def assert_no_prohibited_keys(value, path: str = "$" ) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in PROHIBITED_KEYS:
                fail(f"prohibited evidence key at {path}.{key}")
            assert_no_prohibited_keys(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            assert_no_prohibited_keys(child, f"{path}[{index}]")


def verify_latency(stored: dict, values: list[float], label: str) -> None:
    calculated = latency_summary(values)
    if stored.get("count") != calculated["count"]:
        fail(f"{label} count mismatch")
    for key in ("p50_ms", "p95_ms", "p99_ms", "max_ms"):
        if not close(stored.get(key), calculated[key]):
            fail(f"{label} {key} mismatch")
    if stored.get("percentile_method") != "nearest-rank":
        fail(f"{label} percentile method mismatch")


def verify_if05(evidence: dict) -> None:
    section = evidence["if05"]
    normal = section["normal"]
    records = normal["requests"]
    if len(records) != 100:
        fail("IF-05 must retain 100 measured request records")
    successful = [row for row in records if row.get("success") is True]
    if len(successful) != 100:
        fail("IF-05 formal run requires 100 successful measured requests")
    if normal.get("attempt_count") != 100 or normal.get("success_count") != 100:
        fail("IF-05 aggregate request counts mismatch")
    if normal.get("failure_count") != 0:
        fail("IF-05 formal run has failures")
    rounds = {(row.get("round"), row.get("query_id")) for row in records}
    if len(rounds) != 100:
        fail("IF-05 measured round/query identity is incomplete or duplicated")

    verify_latency(
        normal["embed_latency"],
        [float(row["embed_ms"]) for row in successful],
        "IF-05 Embed",
    )
    verify_latency(
        normal["non_if05_e2e_latency"],
        [float(row["non_if05_e2e_ms"]) for row in successful],
        "IF-05 non-IF05 E2E",
    )
    verify_latency(
        normal["client_e2e_latency"],
        [float(row["client_e2e_ms"]) for row in successful],
        "IF-05 client E2E",
    )

    decision = section["decision"]
    p99_candidate = ceil_to(float(normal["embed_latency"]["p99_ms"]), 10)
    upper_bound = floor_to(
        max(0.0, 2000.0 - float(normal["non_if05_e2e_latency"]["p95_ms"])),
        10,
    )
    viable = p99_candidate > 0 and p99_candidate <= upper_bound
    if decision.get("retry_count") != 0:
        fail("IF-05 retry must remain zero")
    if decision.get("observed_timeout_p99_candidate_ms") != p99_candidate:
        fail("IF-05 timeout p99 candidate mismatch")
    if decision.get("timeout_upper_bound_ms") != upper_bound:
        fail("IF-05 timeout upper bound mismatch")
    if decision.get("viable") is not viable:
        fail("IF-05 timeout viability mismatch")
    expected_timeout = p99_candidate if viable else None
    if decision.get("timeout_candidate_ms") != expected_timeout:
        fail("IF-05 formal timeout candidate mismatch")

    faults = section["fault_injection"]["records"]
    if len(faults) != len(IF05_CASES) * 3:
        fail("IF-05 fault evidence count mismatch")
    seen: dict[str, int] = {}
    for row in faults:
        case = row.get("case")
        if case not in IF05_CASES:
            fail("IF-05 unknown fault case")
        seen[case] = seen.get(case, 0) + 1
        if row.get("http_status") != 503 or row.get("ierr07") is not True:
            fail(f"IF-05 {case} did not return IERR-07/503")
        if row.get("vector_search_executed") is not False:
            fail(f"IF-05 {case} executed vector search")
        if row.get("data_changed") is not False:
            fail(f"IF-05 {case} changed data")
        expected_posts = 0 if case == "generation_condition_mismatch" else 1
        if row.get("embedding_post_attempts") != expected_posts:
            fail(f"IF-05 {case} retry/attempt contract mismatch")
    if any(seen.get(case) != 3 for case in IF05_CASES):
        fail("IF-05 requires three repetitions per fault case")


def verify_if03(evidence: dict) -> None:
    section = evidence["if03"]
    normal = section["normal"]
    records = normal["requests"]
    successful = [row for row in records if row.get("success") is True]
    if not records or len(successful) != len(records):
        fail("IF-03 formal normal measurement must contain only successful calls")
    if normal.get("request_count") != len(records):
        fail("IF-03 request count mismatch")
    if normal.get("success_count") != len(successful) or normal.get("failure_count") != 0:
        fail("IF-03 aggregate success counts mismatch")
    verify_latency(
        normal["latency"],
        [float(row["latency_ms"]) for row in successful],
        "IF-03",
    )

    articles = normal["articles"]
    if len(articles) != evidence.get("corpus_article_count"):
        fail("IF-03 article measurement count mismatch")
    if sum(int(row["embedding_count"]) for row in articles) != len(records):
        fail("IF-03 embedding count cannot reproduce request count")
    max_article = max(float(row["total_ms"]) for row in articles)
    if not close(normal.get("max_article_total_ms"), max_article):
        fail("IF-03 max article time mismatch")

    timeout_candidate = ceil_to(float(normal["latency"]["p99_ms"]), 100)
    decision = section["decision"]
    if decision.get("observed_timeout_candidate_ms") != timeout_candidate:
        fail("IF-03 timeout candidate mismatch")
    if decision.get("timeout_candidate_ms") != timeout_candidate:
        fail("IF-03 formal timeout candidate mismatch")
    if decision.get("article_budget_ms") != ARTICLE_BUDGET_MS:
        fail("IF-03 article budget mismatch")

    faults = section["fault_injection"]["records"]
    if len(faults) != len(IF03_TRANSIENT_CASES) * 3 * 3:
        fail("IF-03 transient fault evidence count mismatch")
    matrix: dict[tuple[str, int], int] = {}
    for row in faults:
        case = row.get("fault_case")
        retries = row.get("retry_count")
        if case not in IF03_TRANSIENT_CASES or retries not in {0, 1, 2}:
            fail("IF-03 transient fault matrix contains invalid case")
        matrix[(case, retries)] = matrix.get((case, retries), 0) + 1
        if row.get("partial_commit") is not False:
            fail("IF-03 transient failure produced partial commit")
        if retries == 0:
            if row.get("success") is not False or row.get("repository_replace_calls") != 0:
                fail("IF-03 retry=0 unexpectedly recovered or wrote data")
        else:
            if row.get("success") is not True or row.get("repository_replace_calls") != 1:
                fail("IF-03 retry candidate failed deterministic recovery")
    if any(matrix.get((case, retries)) != 3 for case in IF03_TRANSIENT_CASES for retries in (0, 1, 2)):
        fail("IF-03 transient cases require three repetitions")

    nonretry = section["fault_injection"]["non_retryable_records"]
    if len(nonretry) != len(IF03_NONRETRY_CASES) * 3:
        fail("IF-03 non-retryable fault evidence count mismatch")
    seen: dict[str, int] = {}
    for row in nonretry:
        case = row.get("fault_case")
        if case not in IF03_NONRETRY_CASES:
            fail("IF-03 unknown non-retryable case")
        seen[case] = seen.get(case, 0) + 1
        if row.get("success") is not False:
            fail(f"IF-03 non-retryable {case} unexpectedly succeeded")
        if row.get("total_attempt_count") != 1:
            fail(f"IF-03 non-retryable {case} was retried")
        if row.get("repository_replace_calls") != 0 or row.get("partial_commit") is not False:
            fail(f"IF-03 non-retryable {case} wrote data")
        expected_posts = 0 if case == "generation_condition_mismatch" else 1
        if row.get("embedding_post_attempts") != expected_posts:
            fail(f"IF-03 non-retryable {case} post attempt mismatch")
    if any(seen.get(case) != 3 for case in IF03_NONRETRY_CASES):
        fail("IF-03 non-retryable cases require three repetitions")

    raw_summary = retry_summary(faults)
    selected, evaluated = choose_if03_retry(
        raw_summary,
        max_article,
        timeout_candidate,
    )
    stored_summary = section["fault_injection"]["retry_summary"]
    if stored_summary != evaluated:
        fail("IF-03 retry aggregate cannot be reproduced from raw evidence")
    if decision.get("observed_retry_candidate") != selected:
        fail("IF-03 observed retry candidate mismatch")
    if decision.get("retry_candidate") != selected:
        fail("IF-03 formal retry candidate mismatch")


def verify(evidence: dict, dataset: dict, expected_commit: str) -> None:
    validate_dataset(dataset, expected_kind="acceptance")
    assert_no_prohibited_keys(evidence)
    if evidence.get("status") != "ok" or evidence.get("exit_code") != 0:
        fail("Phase 4 evidence is not a successful run")
    if evidence.get("target_git_commit") != expected_commit:
        fail("target commit mismatch")
    if evidence.get("config_id") != "phase4-external-calls":
        fail("Phase 4 config ID mismatch")
    if evidence.get("selected_chunk_configuration") != PHASE4_CONFIG.config_id:
        fail("selected chunk configuration mismatch")
    if evidence.get("result_limit") != PHASE4_RESULT_LIMIT:
        fail("result limit mismatch")
    if evidence.get("dataset_version") != dataset.get("dataset_version"):
        fail("dataset version mismatch")
    if evidence.get("dataset_sha256") != dataset.get("dataset_sha256"):
        fail("dataset SHA mismatch")
    if evidence.get("restore_status") != "restored":
        fail("runtime restore was not verified")
    if evidence.get("formal_evaluable") is not True:
        fail("shared Ollama environment was not clean")
    environment = evidence.get("ollama_environment", {})
    if environment.get("performance_evaluable") is not True:
        fail("Ollama workload gate failed")
    if evidence["if03"]["decision"].get("formal_evaluable") is not True:
        fail("IF-03 decision is not formally evaluable")
    if evidence["if05"]["decision"].get("formal_evaluable") is not True:
        fail("IF-05 decision is not formally evaluable")
    verify_if03(evidence)
    verify_if05(evidence)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    verify(evidence, dataset, args.expected_commit)
    print("PHASE4_EXTERNAL_CALLS_EVIDENCE=verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
