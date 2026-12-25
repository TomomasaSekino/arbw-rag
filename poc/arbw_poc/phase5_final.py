from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import shlex
import sys

from .chunk_tuning import configuration
from .config import get_settings
from .dataset import validate_dataset
from .embedding_client import build_embedding_client
from .phase2_quality import validate_gold_bindings
from .phase2_runner import ARTICLE_BUDGET_MS, measure_configuration_run
from .phase3_acceptance import _call_search, _observe_ollama
from .phase3_evidence import aggregate_candidate, summarize_ollama_environment
from .phase3_runner import (
    PHASE3_PORT,
    RESTORE_COMPLETED,
    RESTORE_FAILED,
    capture_runtime_snapshots,
    delete_non_corpus_runtime_rows,
    fetch_published_corpus,
    restore_runtime,
    runtime_article_ids,
    start_api,
    stop_api,
)
from .phase4_common import (
    PHASE4_CONFIG,
    PHASE4_RESULT_LIMIT,
    RecordingEmbeddingClient,
    ceil_to,
    choose_if03_retry,
    floor_to,
    latency_summary,
    retry_summary,
    utc_now,
)
from .phase4_faults import (
    run_if03_nonretry_faults,
    run_if03_retry_faults,
    run_if05_faults,
)
from .repository import Repository

STAGE_INDEX = "index"
STAGE_SEARCH = "search"
STAGE_FAULT = "fault_injection"
STAGE_RESTORE = "restore"
STAGE_CONFIGURATION = "configuration"
RESTORE_NOT_REQUIRED = "not_required"


class Phase5RunError(RuntimeError):
    def __init__(self, stage: str, cause: BaseException, restore_status: str, diagnostics: dict | None = None) -> None:
        super().__init__(stage)
        self.stage = stage
        self.cause = cause
        self.restore_status = restore_status
        self.diagnostics = diagnostics or {}


def _safe_articles(rows: list[dict]) -> list[dict]:
    fields = (
        "article_id", "chunk_count", "embedding_count", "embedding_total_ms",
        "repository_write_ms", "total_ms", "within_article_budget",
    )
    return [{key: row[key] for key in fields} for row in rows]


async def _measure_search(dataset: dict, queries: list[dict], settings) -> dict:
    import httpx

    process = await start_api()
    records: list[dict] = []
    observations: list[dict] = []
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PHASE3_PORT}", timeout=30) as client:
            observations.append(await _observe_ollama(settings, "phase5_before_warmup"))
            for item in queries:
                records.append(await _call_search(client, item, "warmup", 0))
            observations.append(await _observe_ollama(settings, "phase5_after_warmup"))
            for round_number in range(1, 6):
                observations.append(await _observe_ollama(settings, f"phase5_before_round_{round_number}"))
                for item in queries:
                    records.append(await _call_search(client, item, "measured", round_number))
                observations.append(await _observe_ollama(settings, f"phase5_after_round_{round_number}"))
    finally:
        await stop_api(process)

    environment = summarize_ollama_environment(observations)
    warmup, quality, performance = aggregate_candidate(dataset, records, environment)
    measured = [row for row in records if row["phase"] == "measured"]
    successful = [row for row in measured if row["success"] is True]
    if len(measured) != 100 or len(successful) != 100:
        raise RuntimeError("Phase 5 search measurement requires 100 successful requests")

    embed_values = [float(row["embed_ms"]) for row in successful]
    e2e_values = [float(row["e2e_ms"]) for row in successful]
    non_if05_values = [max(0.0, float(row["e2e_ms"]) - float(row["embed_ms"])) for row in successful]
    return {
        "warmup": warmup,
        "quality": quality,
        "performance": performance,
        "ollama_environment": environment,
        "requests": records,
        "if05": {
            "embed_latency": latency_summary(embed_values),
            "non_if05_e2e_latency": latency_summary(non_if05_values),
            "client_e2e_latency": latency_summary(e2e_values),
        },
    }


def _classify(formal: bool, passes: bool) -> str:
    if not formal:
        return "additional_measurement_required"
    return "adopted" if passes else "rejected"


async def run_phase5(dataset: dict, context: dict) -> dict:
    queries = validate_dataset(dataset, expected_kind="acceptance")
    if len(queries) != 20:
        raise ValueError("Phase 5 requires the approved 20-query acceptance dataset")

    settings = get_settings()
    baseline = configuration(settings.chunk_size, settings.chunk_overlap)
    original_ids = runtime_article_ids(settings.database_dsn)
    original = capture_runtime_snapshots(settings.database_dsn, original_ids)
    corpus = await fetch_published_corpus(settings)
    published_ids = {article.article_id for article in corpus}
    validate_gold_bindings(corpus, queries, baseline)

    repository = Repository(settings.database_dsn)
    real_embedder = build_embedding_client(settings)
    recorder = RecordingEmbeddingClient(real_embedder)
    article_measurements: list[dict] = []
    primary: tuple[str, BaseException] | None = None
    result: dict | None = None
    current_stage = STAGE_INDEX

    try:
        delete_non_corpus_runtime_rows(repository, original_ids, published_ids, context["run_id"])
        index_observations = [await _observe_ollama(settings, "phase5_before_index")]
        for article in corpus:
            measurement = await measure_configuration_run(
                article,
                PHASE4_CONFIG,
                recorder,
                repository,
                f"{context['run_id']}:{PHASE4_CONFIG.config_id}:index:{article.article_id}",
            )
            article_measurements.append({"article_id": article.article_id, **measurement})
        index_observations.append(await _observe_ollama(settings, "phase5_after_index"))
        print(f"PHASE5_STAGE={STAGE_INDEX}_complete articles={len(article_measurements)} requests={len(recorder.records)}")

        current_stage = STAGE_SEARCH
        search = await _measure_search(dataset, queries, settings)
        print(
            f"PHASE5_STAGE={STAGE_SEARCH}_complete top5={search['quality']['top5_hits']}/20 "
            f"success={search['performance']['success_count']}/100"
        )

        all_observations = index_observations + search["ollama_environment"]["observations"]
        environment = summarize_ollama_environment(all_observations)
        formal_evaluable = bool(environment["performance_evaluable"])

        if03_success = [row for row in recorder.records if row.get("success") is True]
        if not if03_success or len(if03_success) != len(recorder.records):
            raise RuntimeError("Phase 5 IF-03 normal measurement contains failures")
        if03_latency = latency_summary([float(row["latency_ms"]) for row in if03_success])
        if03_timeout = ceil_to(float(if03_latency["p99_ms"]), 100)
        max_article_ms = max(float(row["total_ms"]) for row in article_measurements)
        perf03_pass = all(bool(row["within_article_budget"]) for row in article_measurements)

        if05_embed = search["if05"]["embed_latency"]
        if05_non = search["if05"]["non_if05_e2e_latency"]
        if05_candidate = ceil_to(float(if05_embed["p99_ms"]), 10)
        if05_upper = floor_to(max(0.0, 2000.0 - float(if05_non["p95_ms"])), 10)
        if05_viable = if05_candidate > 0 and if05_candidate <= if05_upper

        current_stage = STAGE_FAULT
        if05_faults = await run_if05_faults()
        if03_faults = await run_if03_retry_faults()
        if03_nonretry = await run_if03_nonretry_faults()
        selected_retry, retry_evaluation = choose_if03_retry(
            retry_summary(if03_faults), max_article_ms, if03_timeout
        )
        print(f"PHASE5_STAGE={STAGE_FAULT}_complete")

        quality_pass = bool(search["quality"]["pass"])
        performance_pass = bool(search["performance"]["pass"])
        dopen01_pass = quality_pass and performance_pass and perf03_pass
        dopen02_pass = quality_pass and performance_pass

        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase5-final",
            "captured_at": utc_now(),
            "execution_command": context["execution_command"],
            "exit_code": 0,
            "vm_state": context["vm_state"],
            "status": "ok",
            "dataset_version": dataset["dataset_version"],
            "dataset_sha256": dataset["dataset_sha256"],
            "selected_chunk_configuration": PHASE4_CONFIG.config_id,
            "result_limit": PHASE4_RESULT_LIMIT,
            "corpus_article_count": len(corpus),
            "formal_evaluable": formal_evaluable,
            "ollama_environment": environment,
            "index": {
                "request_count": len(recorder.records),
                "success_count": len(if03_success),
                "failure_count": len(recorder.records) - len(if03_success),
                "latency": if03_latency,
                "requests": recorder.records,
                "articles": _safe_articles(article_measurements),
                "max_article_total_ms": round(max_article_ms, 3),
                "nfr_perf03_pass": perf03_pass,
            },
            "search": search,
            "faults": {
                "if05": if05_faults,
                "if03_transient": if03_faults,
                "if03_nonretryable": if03_nonretry,
                "if03_retry_summary": retry_evaluation,
            },
            "nopen02_partial": {
                "if03_timeout_ms": if03_timeout if formal_evaluable else None,
                "if03_retry": selected_retry if formal_evaluable else None,
                "if05_timeout_ms": if05_candidate if formal_evaluable and if05_viable else None,
                "if05_timeout_upper_bound_ms": if05_upper,
                "if05_retry": 0,
                "remaining_open": True,
            },
            "decision": {
                "nfr_qlt_01_pass": quality_pass and formal_evaluable,
                "nfr_perf_01_pass": performance_pass and formal_evaluable,
                "nfr_perf_03_pass": perf03_pass and formal_evaluable,
                "dopen_01": {
                    "value": PHASE4_CONFIG.config_id if dopen01_pass and formal_evaluable else None,
                    "classification": _classify(formal_evaluable, dopen01_pass),
                    "capacity_basis": "Phase 2 accepted 1000-article projection",
                },
                "dopen_02": {
                    "value": PHASE4_RESULT_LIMIT if dopen02_pass and formal_evaluable else None,
                    "classification": _classify(formal_evaluable, dopen02_pass),
                },
            },
        }
    except Exception as exc:
        primary = (current_stage, exc)
    finally:
        try:
            await restore_runtime(
                repository, original, published_ids, baseline, real_embedder, context["run_id"]
            )
        except Exception as restore_exc:
            if primary is None:
                raise Phase5RunError(STAGE_RESTORE, restore_exc, RESTORE_FAILED) from restore_exc
            raise Phase5RunError(primary[0], primary[1], RESTORE_FAILED) from primary[1]

    if primary is not None:
        raise Phase5RunError(
            primary[0], primary[1], RESTORE_COMPLETED,
            {"completed_article_count": len(article_measurements)},
        ) from primary[1]
    if result is None:
        raise RuntimeError("Phase 5 produced no result")
    result["restore_status"] = RESTORE_COMPLETED
    result["end_state_configuration"] = baseline.config_id
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--vm-state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    context = {
        "run_id": args.run_id,
        "target_git_commit": args.target_git_commit,
        "execution_command": shlex.join(sys.argv),
        "vm_state": json.loads(args.vm_state.read_text(encoding="utf-8")),
    }
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    try:
        result = asyncio.run(run_phase5(dataset, context))
        exit_code = 0
    except Phase5RunError as exc:
        result = {
            "run_id": context["run_id"], "target_git_commit": context["target_git_commit"],
            "config_id": "phase5-final", "captured_at": utc_now(),
            "execution_command": context["execution_command"], "exit_code": 1,
            "vm_state": context["vm_state"], "status": "error",
            "failure_stage": exc.stage, "error_type": type(exc.cause).__name__,
            "restore_status": exc.restore_status, "diagnostics": exc.diagnostics,
        }
        exit_code = 1
    except Exception as exc:
        result = {
            "run_id": context["run_id"], "target_git_commit": context["target_git_commit"],
            "config_id": "phase5-final", "captured_at": utc_now(),
            "execution_command": context["execution_command"], "exit_code": 1,
            "vm_state": context["vm_state"], "status": "error",
            "failure_stage": STAGE_CONFIGURATION, "error_type": type(exc).__name__,
            "restore_status": RESTORE_NOT_REQUIRED,
        }
        exit_code = 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PHASE5_FINAL={result['status']} run_id={context['run_id']}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
