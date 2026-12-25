from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import json
import shlex
import sys
from time import perf_counter

import httpx

from .chunk_tuning import configuration
from .config import get_settings
from .dataset import validate_dataset
from .embedding_client import build_embedding_client
from .evaluate import validate_search_payload
from .phase2_runner import ARTICLE_BUDGET_MS, measure_configuration_run
from .phase3_acceptance import _observe_ollama
from .phase3_evidence import summarize_ollama_environment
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
    IF05_MEASURED_ROUNDS,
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


STAGE_IF03_NORMAL = "if03_normal"
STAGE_IF05_NORMAL = "if05_normal"
STAGE_FAULT_INJECTION = "fault_injection"
STAGE_RESTORE = "restore"
STAGE_CONFIGURATION = "configuration"
RESTORE_NOT_REQUIRED = "not_required"


class IF05NormalMeasurementError(RuntimeError):
    """Carry safe IF-05 request evidence when the 100-request contract fails."""

    def __init__(
        self,
        records: list[dict],
        observations: list[dict],
        warmup_success: int,
        warmup_failure: int,
    ) -> None:
        super().__init__("IF-05 normal measurement incomplete")
        self.records = records
        self.observations = observations
        self.warmup_success = warmup_success
        self.warmup_failure = warmup_failure


class Phase4RunError(RuntimeError):
    """Preserve the primary Phase 4 failure and the runtime restore outcome."""

    def __init__(
        self,
        stage: str,
        cause: BaseException,
        restore_status: str,
        diagnostics: dict | None = None,
    ) -> None:
        super().__init__(stage)
        self.stage = stage
        self.cause = cause
        self.restore_status = restore_status
        self.diagnostics = diagnostics or {}


def _safe_article_measurements(rows: list[dict]) -> list[dict]:
    safe_fields = (
        "article_id",
        "chunk_count",
        "embedding_count",
        "embedding_total_ms",
        "repository_write_ms",
        "total_ms",
        "within_article_budget",
    )
    return [{key: row[key] for key in safe_fields} for row in rows]


def _failure_diagnostics(
    stage: str,
    cause: BaseException,
    recorder: RecordingEmbeddingClient,
    article_measurements: list[dict],
) -> dict:
    if stage == STAGE_IF03_NORMAL:
        successful = [row for row in recorder.records if row.get("success") is True]
        return {
            "if03_failure": {
                "request_count": len(recorder.records),
                "success_count": len(successful),
                "failure_count": len(recorder.records) - len(successful),
                "completed_article_count": len(article_measurements),
                "requests": recorder.records,
                "articles": _safe_article_measurements(article_measurements),
            }
        }
    if stage == STAGE_IF05_NORMAL and isinstance(
        cause, IF05NormalMeasurementError
    ):
        successful = [row for row in cause.records if row.get("success") is True]
        return {
            "if05_failure": {
                "attempt_count": len(cause.records),
                "success_count": len(successful),
                "failure_count": len(cause.records) - len(successful),
                "warmup": {
                    "attempt_count": cause.warmup_success + cause.warmup_failure,
                    "success_count": cause.warmup_success,
                    "failure_count": cause.warmup_failure,
                    "excluded_from_decision": True,
                },
                "requests": cause.records,
                "ollama_observations": cause.observations,
            }
        }
    return {}


async def measure_if05_normal(
    queries: list[dict], settings
) -> tuple[dict, list[dict], list[dict]]:
    observations: list[dict] = []
    records: list[dict] = []
    process = await start_api()
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{PHASE3_PORT}",
            timeout=30,
        ) as client:
            observations.append(
                await _observe_ollama(settings, "phase4_before_warmup")
            )
            warmup_success = 0
            warmup_failure = 0
            for item in queries:
                try:
                    response = await client.post(
                        "/search",
                        json={"query": item["query"], "limit": 20},
                    )
                    if response.is_error:
                        warmup_failure += 1
                        continue
                    validate_search_payload(response.json(), PHASE4_RESULT_LIMIT)
                except Exception:
                    warmup_failure += 1
                    continue
                warmup_success += 1
            observations.append(
                await _observe_ollama(settings, "phase4_after_warmup")
            )

            for round_number in range(1, IF05_MEASURED_ROUNDS + 1):
                observations.append(
                    await _observe_ollama(
                        settings, f"phase4_before_round_{round_number}"
                    )
                )
                for item in queries:
                    started = perf_counter()
                    try:
                        response = await client.post(
                            "/search",
                            json={"query": item["query"], "limit": 20},
                        )
                    except httpx.HTTPError as exc:
                        client_e2e_ms = (perf_counter() - started) * 1000
                        records.append(
                            {
                                "round": round_number,
                                "query_id": item["id"],
                                "success": False,
                                "http_status": None,
                                "error_type": type(exc).__name__,
                                "client_e2e_ms": round(client_e2e_ms, 3),
                            }
                        )
                        continue
                    client_e2e_ms = (perf_counter() - started) * 1000
                    if response.is_error:
                        records.append(
                            {
                                "round": round_number,
                                "query_id": item["id"],
                                "success": False,
                                "http_status": response.status_code,
                                "error_type": "HTTPErrorResponse",
                                "client_e2e_ms": round(client_e2e_ms, 3),
                            }
                        )
                        continue
                    try:
                        payload = response.json()
                        validate_search_payload(payload, PHASE4_RESULT_LIMIT)
                        embed_ms = float(payload["embed_ms"])
                        vector_ms = float(payload["vector_ms"])
                        format_ms = float(payload["format_ms"])
                        server_total_ms = float(payload["total_ms"])
                    except Exception as exc:
                        records.append(
                            {
                                "round": round_number,
                                "query_id": item["id"],
                                "success": False,
                                "http_status": response.status_code,
                                "error_type": type(exc).__name__,
                                "client_e2e_ms": round(client_e2e_ms, 3),
                            }
                        )
                        continue
                    records.append(
                        {
                            "round": round_number,
                            "query_id": item["id"],
                            "success": True,
                            "http_status": response.status_code,
                            "client_e2e_ms": round(client_e2e_ms, 3),
                            "embed_ms": round(embed_ms, 3),
                            "vector_ms": round(vector_ms, 3),
                            "format_ms": round(format_ms, 3),
                            "server_total_ms": round(server_total_ms, 3),
                            "non_if05_e2e_ms": round(
                                max(0.0, client_e2e_ms - embed_ms), 3
                            ),
                        }
                    )
                observations.append(
                    await _observe_ollama(
                        settings, f"phase4_after_round_{round_number}"
                    )
                )
    finally:
        await stop_api(process)

    successful = [row for row in records if row["success"]]
    if len(records) != 100 or len(successful) != 100:
        raise IF05NormalMeasurementError(
            records,
            observations,
            warmup_success,
            warmup_failure,
        )
    embed_values = [float(row["embed_ms"]) for row in successful]
    non_if05_values = [float(row["non_if05_e2e_ms"]) for row in successful]
    e2e_values = [float(row["client_e2e_ms"]) for row in successful]
    summary = {
        "attempt_count": len(records),
        "success_count": len(successful),
        "failure_count": len(records) - len(successful),
        "warmup": {
            "attempt_count": len(queries),
            "success_count": warmup_success,
            "failure_count": warmup_failure,
            "excluded_from_decision": True,
        },
        "embed_latency": latency_summary(embed_values),
        "non_if05_e2e_latency": latency_summary(non_if05_values),
        "client_e2e_latency": latency_summary(e2e_values),
    }
    return summary, records, observations


async def run_phase4(dataset: dict, context: dict) -> dict:
    queries = validate_dataset(dataset, expected_kind="acceptance")
    if len(queries) != 20:
        raise ValueError(
            "Phase 4 requires the approved 20-query acceptance dataset"
        )

    settings = get_settings()
    baseline = configuration(settings.chunk_size, settings.chunk_overlap)
    original_ids = runtime_article_ids(settings.database_dsn)
    original = capture_runtime_snapshots(settings.database_dsn, original_ids)
    corpus = await fetch_published_corpus(settings)
    published_ids = {article.article_id for article in corpus}

    repository = Repository(settings.database_dsn)
    real_embedder = build_embedding_client(settings)
    recorder = RecordingEmbeddingClient(real_embedder)
    article_measurements: list[dict] = []
    observations: list[dict] = []
    primary: tuple[str, BaseException] | None = None
    result: dict | None = None
    current_stage = STAGE_IF03_NORMAL

    try:
        delete_non_corpus_runtime_rows(
            repository,
            original_ids,
            published_ids,
            context["run_id"],
        )
        observations.append(
            await _observe_ollama(settings, "phase4_before_if03")
        )
        for article in corpus:
            measurement = await measure_configuration_run(
                article,
                PHASE4_CONFIG,
                recorder,  # type: ignore[arg-type]
                repository,
                (
                    f"{context['run_id']}:{PHASE4_CONFIG.config_id}:"
                    f"if03:{article.article_id}"
                ),
            )
            article_measurements.append(
                {"article_id": article.article_id, **measurement}
            )
        observations.append(
            await _observe_ollama(settings, "phase4_after_if03")
        )
        print(
            f"PHASE4_STAGE={STAGE_IF03_NORMAL}_complete "
            f"articles={len(article_measurements)} requests={len(recorder.records)}"
        )

        if03_success = [row for row in recorder.records if row["success"]]
        if03_latencies = [float(row["latency_ms"]) for row in if03_success]
        if not if03_latencies:
            raise RuntimeError(
                "IF-03 normal measurement produced no successful calls"
            )

        current_stage = STAGE_IF05_NORMAL
        if05_summary, if05_records, if05_observations = (
            await measure_if05_normal(queries, settings)
        )
        observations.extend(if05_observations)
        print(
            f"PHASE4_STAGE={STAGE_IF05_NORMAL}_complete "
            f"requests={len(if05_records)} failures={if05_summary['failure_count']}"
        )
        environment = summarize_ollama_environment(observations)
        formal_evaluable = bool(environment["performance_evaluable"])

        if05_p99 = float(if05_summary["embed_latency"]["p99_ms"])
        non_if05_p95 = float(
            if05_summary["non_if05_e2e_latency"]["p95_ms"]
        )
        if05_candidate = ceil_to(if05_p99, 10)
        if05_upper_bound = floor_to(
            max(0.0, 2000.0 - non_if05_p95), 10
        )
        if05_viable = (
            if05_candidate > 0 and if05_candidate <= if05_upper_bound
        )

        if03_summary = latency_summary(if03_latencies)
        if03_timeout = ceil_to(float(if03_summary["p99_ms"]), 100)
        max_article_ms = max(
            float(row["total_ms"]) for row in article_measurements
        )

        current_stage = STAGE_FAULT_INJECTION
        if05_faults = await run_if05_faults()
        if03_faults = await run_if03_retry_faults()
        if03_nonretry_faults = await run_if03_nonretry_faults()
        retries = retry_summary(if03_faults)
        selected_retry, retry_evaluation = choose_if03_retry(
            retries,
            max_article_ms,
            if03_timeout,
        )
        print(f"PHASE4_STAGE={STAGE_FAULT_INJECTION}_complete")

        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase4-external-calls",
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
            "if03": {
                "normal": {
                    "request_count": len(recorder.records),
                    "success_count": len(if03_success),
                    "failure_count": (
                        len(recorder.records) - len(if03_success)
                    ),
                    "latency": if03_summary,
                    "requests": recorder.records,
                    "articles": _safe_article_measurements(article_measurements),
                    "max_article_total_ms": round(max_article_ms, 3),
                },
                "fault_injection": {
                    "repetitions_per_case": 3,
                    "records": if03_faults,
                    "non_retryable_records": if03_nonretry_faults,
                    "retry_summary": retry_evaluation,
                },
                "decision": {
                    "formal_evaluable": formal_evaluable,
                    "timeout_candidate_ms": (
                        if03_timeout if formal_evaluable else None
                    ),
                    "observed_timeout_candidate_ms": if03_timeout,
                    "retry_candidate": (
                        selected_retry if formal_evaluable else None
                    ),
                    "observed_retry_candidate": selected_retry,
                    "article_budget_ms": ARTICLE_BUDGET_MS,
                },
            },
            "if05": {
                "normal": {
                    **if05_summary,
                    "requests": if05_records,
                },
                "fault_injection": {
                    "repetitions_per_case": 3,
                    "records": if05_faults,
                },
                "decision": {
                    "formal_evaluable": formal_evaluable,
                    "retry_count": 0,
                    "timeout_candidate_ms": (
                        if05_candidate
                        if formal_evaluable and if05_viable
                        else None
                    ),
                    "observed_timeout_p99_candidate_ms": if05_candidate,
                    "timeout_upper_bound_ms": if05_upper_bound,
                    "viable": formal_evaluable and if05_viable,
                },
            },
            "restore_status": RESTORE_COMPLETED,
            "end_state_configuration": baseline.config_id,
        }
    except Exception as exc:
        primary = (current_stage, exc)
    finally:
        diagnostics = (
            _failure_diagnostics(
                primary[0],
                primary[1],
                recorder,
                article_measurements,
            )
            if primary is not None
            else {}
        )
        try:
            await restore_runtime(
                repository,
                original,
                published_ids,
                baseline,
                real_embedder,
                context["run_id"],
            )
        except Exception as restore_exc:
            if primary is None:
                raise Phase4RunError(
                    STAGE_RESTORE,
                    restore_exc,
                    RESTORE_FAILED,
                ) from restore_exc
            raise Phase4RunError(
                primary[0],
                primary[1],
                RESTORE_FAILED,
                diagnostics,
            ) from primary[1]

    if primary is not None:
        raise Phase4RunError(
            primary[0],
            primary[1],
            RESTORE_COMPLETED,
            diagnostics,
        ) from primary[1]
    if result is None:
        raise RuntimeError("Phase 4 produced no result")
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
        result = asyncio.run(run_phase4(dataset, context))
        exit_code = 0
    except Phase4RunError as exc:
        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase4-external-calls",
            "captured_at": utc_now(),
            "execution_command": context["execution_command"],
            "exit_code": 1,
            "vm_state": context["vm_state"],
            "status": "error",
            "failure_stage": exc.stage,
            "error_type": type(exc.cause).__name__,
            "restore_status": exc.restore_status,
            **exc.diagnostics,
        }
        exit_code = 1
    except Exception as exc:
        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase4-external-calls",
            "captured_at": utc_now(),
            "execution_command": context["execution_command"],
            "exit_code": 1,
            "vm_state": context["vm_state"],
            "status": "error",
            "failure_stage": STAGE_CONFIGURATION,
            "error_type": type(exc).__name__,
            "restore_status": RESTORE_NOT_REQUIRED,
        }
        exit_code = 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"PHASE4_EXTERNAL_CALLS={result['status']} "
        f"run_id={context['run_id']}"
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
