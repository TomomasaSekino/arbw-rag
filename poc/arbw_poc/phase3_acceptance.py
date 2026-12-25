from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import sys
from time import perf_counter

import httpx

from .chunk_tuning import configuration
from .config import get_settings
from .dataset import validate_dataset
from .embedding_client import build_embedding_client
from .phase2_quality import validate_gold_bindings
from .phase3_evidence import (
    aggregate_candidate,
    failed_ollama_observation,
    failed_request_record,
    successful_ollama_observation,
    successful_request_record,
    summarize_ollama_environment,
)
from .phase3_runner import (
    PHASE3_CONFIGURATIONS,
    PHASE3_PORT,
    PHASE3_RESULT_LIMIT,
    RESTORE_COMPLETED,
    RESTORE_FAILED,
    Phase3RunError,
    capture_runtime_snapshots,
    delete_non_corpus_runtime_rows,
    fetch_published_corpus,
    index_corpus,
    map_gold_chunks_for_configuration,
    restore_runtime,
    runtime_article_ids,
    start_api,
    stop_api,
)
from .repository import Repository
from .evaluate import validate_search_payload


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _observe_ollama(settings, stage: str) -> dict:
    observed_at = _utc_now()
    try:
        async with httpx.AsyncClient(
            base_url=str(settings.embedding_url).rstrip("/"), timeout=5
        ) as client:
            response = await client.get("/api/ps")
            response.raise_for_status()
            payload = response.json()
        models = payload.get("models")
        if not isinstance(models, list):
            raise ValueError("Ollama /api/ps response has no models list")
        loaded_models: list[str] = []
        for row in models:
            if not isinstance(row, dict):
                raise ValueError("Ollama /api/ps model entry is invalid")
            name = row.get("model") or row.get("name")
            if not isinstance(name, str) or not name:
                raise ValueError("Ollama /api/ps model name is missing")
            loaded_models.append(name)
        return successful_ollama_observation(
            stage=stage,
            observed_at=observed_at,
            loaded_models=loaded_models,
        )
    except Exception as exc:
        return failed_ollama_observation(
            stage=stage,
            observed_at=observed_at,
            error_type=type(exc).__name__,
        )


async def _call_search(client: httpx.AsyncClient, item: dict, phase: str, round_number: int) -> dict:
    started_at = _utc_now()
    started = perf_counter()
    try:
        response = await client.post("/search", json={"query": item["query"], "limit": 20})
    except httpx.HTTPError as exc:
        e2e_ms = (perf_counter() - started) * 1000
        return failed_request_record(
            phase=phase,
            round_number=round_number,
            query_id=item["id"],
            started_at=started_at,
            completed_at=_utc_now(),
            http_status=None,
            error_type=type(exc).__name__,
            e2e_ms=e2e_ms,
        )

    e2e_ms = (perf_counter() - started) * 1000
    completed_at = _utc_now()
    if response.is_error:
        return failed_request_record(
            phase=phase,
            round_number=round_number,
            query_id=item["id"],
            started_at=started_at,
            completed_at=completed_at,
            http_status=response.status_code,
            error_type="HTTPErrorResponse",
            e2e_ms=e2e_ms,
        )

    payload = response.json()
    validate_search_payload(payload, PHASE3_RESULT_LIMIT)
    return successful_request_record(
        phase=phase,
        round_number=round_number,
        query_id=item["id"],
        started_at=started_at,
        completed_at=completed_at,
        payload=payload,
        http_status=response.status_code,
        e2e_ms=e2e_ms,
    )


async def evaluate_candidate(dataset: dict, queries: list[dict], config, _gold, _run_id: str, settings) -> dict:
    process = await start_api()
    request_records: list[dict] = []
    ollama_observations: list[dict] = []
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{PHASE3_PORT}", timeout=30
        ) as client:
            ollama_observations.append(await _observe_ollama(settings, "before_warmup"))
            for item in queries:
                request_records.append(await _call_search(client, item, "warmup", 0))
            ollama_observations.append(await _observe_ollama(settings, "after_warmup"))

            for round_number in range(1, 6):
                ollama_observations.append(
                    await _observe_ollama(settings, f"before_round_{round_number}")
                )
                for item in queries:
                    request_records.append(
                        await _call_search(client, item, "measured", round_number)
                    )
                ollama_observations.append(
                    await _observe_ollama(settings, f"after_round_{round_number}")
                )
    finally:
        await stop_api(process)

    ollama_environment = summarize_ollama_environment(ollama_observations)
    warmup, quality, performance = aggregate_candidate(
        dataset, request_records, ollama_environment
    )
    return {
        "config_id": config.config_id,
        "result_limit": PHASE3_RESULT_LIMIT,
        "dataset_version": dataset["dataset_version"],
        "dataset_sha256": dataset["dataset_sha256"],
        "warmup": warmup,
        "quality": quality,
        "performance": performance,
        "ollama_environment": ollama_environment,
        "requests": request_records,
    }


async def run_phase3(dataset: dict, context: dict) -> dict:
    queries = validate_dataset(dataset, expected_kind="acceptance")
    settings = get_settings()
    baseline = configuration(settings.chunk_size, settings.chunk_overlap)
    repository = Repository(settings.database_dsn)
    embedder = build_embedding_client(settings)

    original_ids = runtime_article_ids(settings.database_dsn)
    original = capture_runtime_snapshots(settings.database_dsn, original_ids)
    published = await fetch_published_corpus(settings)
    published_ids = {article.article_id for article in published}
    validate_gold_bindings(published, queries, baseline)

    primary: tuple[str, BaseException] | None = None
    candidates: list[dict] = []
    try:
        delete_non_corpus_runtime_rows(
            repository, original_ids, published_ids, context["run_id"]
        )
        for config in PHASE3_CONFIGURATIONS:
            try:
                await index_corpus(
                    published, config, repository, embedder, context["run_id"]
                )
                gold = map_gold_chunks_for_configuration(
                    published, queries, baseline, config
                )
                candidates.append(
                    await evaluate_candidate(
                        dataset, queries, config, gold, context["run_id"], settings
                    )
                )
            except Exception as exc:
                primary = (config.config_id, exc)
                break
    finally:
        try:
            await restore_runtime(
                repository,
                original,
                published_ids,
                baseline,
                embedder,
                context["run_id"],
            )
        except Exception as restore_exc:
            if primary is None:
                raise Phase3RunError("restore", restore_exc, RESTORE_FAILED) from restore_exc
            raise Phase3RunError(primary[0], primary[1], RESTORE_FAILED) from primary[1]

    if primary is not None:
        raise Phase3RunError(primary[0], primary[1], RESTORE_COMPLETED) from primary[1]

    return {
        "run_id": context["run_id"],
        "target_git_commit": context["target_git_commit"],
        "config_id": "phase3-acceptance",
        "captured_at": _utc_now(),
        "execution_command": context["execution_command"],
        "exit_code": 0,
        "vm_state": context["vm_state"],
        "status": "ok",
        "dataset_version": dataset["dataset_version"],
        "dataset_sha256": dataset["dataset_sha256"],
        "published_article_count": len(published),
        "candidate_count": len(candidates),
        "result_limit": PHASE3_RESULT_LIMIT,
        "candidates": candidates,
        "restore_status": RESTORE_COMPLETED,
        "end_state_configuration": baseline.config_id,
    }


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
        result = asyncio.run(run_phase3(dataset, context))
        exit_code = 0
    except Phase3RunError as exc:
        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase3-acceptance",
            "captured_at": _utc_now(),
            "execution_command": context["execution_command"],
            "exit_code": 1,
            "vm_state": context["vm_state"],
            "status": "error",
            "failure_stage": exc.stage,
            "error_type": type(exc.cause).__name__,
            "restore_status": exc.restore_status,
        }
        exit_code = 1
    except Exception as exc:
        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase3-acceptance",
            "captured_at": _utc_now(),
            "execution_command": context["execution_command"],
            "exit_code": 1,
            "vm_state": context["vm_state"],
            "status": "error",
            "failure_stage": "configuration",
            "error_type": type(exc).__name__,
            "restore_status": "not_required",
        }
        exit_code = 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PHASE3_ACCEPTANCE={result['status']} run_id={context['run_id']}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
