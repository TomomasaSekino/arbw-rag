"""Phase 3 acceptance evaluation for the two surviving chunk configurations.

The approved acceptance20 dataset stays immutable. Its Gold chunks are bound to
runtime baseline chunks, so candidate chunk correctness is derived at runtime by
projecting each baseline Gold source position into the candidate chunking.

The evaluation corpus is the current published WordPress corpus (up to the PoC
100-post safety boundary), not only the Gold articles. Runtime ARBW tables are
restored to their pre-run state on both success and failure.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import signal
import sys
from time import monotonic

import httpx
import psycopg

from .chunk_tuning import ChunkConfiguration, configuration
from .config import get_settings
from .dataset import validate_dataset
from .embedding_client import build_embedding_client
from .evaluate import summarize_performance, validate_search_payload
from .phase2_quality import snapshot_from_wordpress, validate_gold_bindings
from .phase2_runner import ArticleSnapshot, load_article_snapshot, measure_configuration_run
from .repository import Repository
from .text import chunk_text, normalize_html
from .wordpress import WordPressClient


PHASE3_CONFIGURATIONS = (configuration(700, 0), configuration(700, 100))
PHASE3_RESULT_LIMIT = 5
PHASE3_PORT = 18080
RESTORE_COMPLETED = "restored"
RESTORE_FAILED = "restore_failed"
MAX_PUBLISHED_FETCH = 100


class Phase3RunError(RuntimeError):
    def __init__(self, stage: str, cause: BaseException, restore_status: str) -> None:
        super().__init__(stage)
        self.stage = stage
        self.cause = cause
        self.restore_status = restore_status


def runtime_article_ids(dsn: str) -> tuple[int, ...]:
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT article_id FROM articles ORDER BY article_id")
        return tuple(int(row[0]) for row in cursor.fetchall())


def capture_runtime_snapshots(dsn: str, article_ids: tuple[int, ...]) -> dict[int, ArticleSnapshot]:
    return {article_id: load_article_snapshot(dsn, article_id) for article_id in article_ids}


async def fetch_published_corpus(settings) -> list[ArticleSnapshot]:
    if settings.wordpress_base_url is None:
        raise ValueError("WordPress base URL is not configured")
    client = WordPressClient(
        str(settings.wordpress_base_url),
        settings.wordpress_username,
        settings.wordpress_app_password,
        timeout_seconds=settings.wordpress_timeout_seconds,
    )
    rows = await client.fetch_published(MAX_PUBLISHED_FETCH)
    if len(rows) >= MAX_PUBLISHED_FETCH:
        raise ValueError("published corpus reached the PoC fetch safety boundary")
    if not rows:
        raise ValueError("published corpus is empty")
    return [snapshot_from_wordpress(row) for row in rows]


def map_gold_chunks_for_configuration(
    articles: list[ArticleSnapshot],
    queries: list[dict],
    baseline: ChunkConfiguration,
    candidate: ChunkConfiguration,
) -> dict[str, set[tuple[int, int]]]:
    """Map immutable baseline Gold chunks into one candidate chunking.

    The dataset's SHA-bound baseline chunk identity is verified first. For a
    candidate, every chunk with the greatest positive source-range overlap with
    that baseline Gold span is accepted. This avoids the invalid assumption that
    chunk_index has the same meaning after chunk size/overlap changes.
    """
    by_id = {article.article_id: article for article in articles}
    mapped: dict[str, set[tuple[int, int]]] = {}
    for item in queries:
        accepted: set[tuple[int, int]] = set()
        for gold in item["gold_chunks"]:
            article_id = int(gold["article_id"])
            article = by_id.get(article_id)
            if article is None:
                raise ValueError("approved Gold article is absent from published corpus")
            normalized = normalize_html(article.raw_html)
            baseline_chunks = chunk_text(
                normalized, baseline.chunk_size, baseline.chunk_overlap
            )
            baseline_index = int(gold["chunk_index"])
            if baseline_index >= len(baseline_chunks):
                raise ValueError("approved Gold chunk index is outside baseline chunking")
            baseline_chunk = baseline_chunks[baseline_index]
            if baseline_chunk.content_hash != gold["chunk_sha256"]:
                raise ValueError("approved Gold SHA no longer matches baseline chunk")

            candidate_chunks = chunk_text(
                normalized, candidate.chunk_size, candidate.chunk_overlap
            )
            overlaps: list[tuple[int, int]] = []
            for chunk in candidate_chunks:
                overlap = max(
                    0,
                    min(baseline_chunk.end_offset, chunk.end_offset)
                    - max(baseline_chunk.start_offset, chunk.start_offset),
                )
                if overlap:
                    overlaps.append((chunk.index, overlap))
            if not overlaps:
                raise ValueError("baseline Gold span does not map to candidate chunking")
            best = max(overlap for _index, overlap in overlaps)
            accepted.update(
                (article_id, index) for index, overlap in overlaps if overlap == best
            )
        if not accepted:
            raise ValueError("query has no mapped candidate Gold chunks")
        mapped[item["id"]] = accepted
    return mapped


def top5_matches_gold(
    item: dict,
    payload: dict,
    mapped_gold_chunks: set[tuple[int, int]],
) -> bool:
    """Apply the PoC quality contract: correct article OR correct chunk in Top-5."""
    rows = payload["results"][:5]
    returned_articles = {int(row["article_id"]) for row in rows}
    returned_chunks = {
        (int(row["article_id"]), int(row["chunk_index"])) for row in rows
    }
    gold_articles = {int(article_id) for article_id in item["gold_article_ids"]}
    return bool(
        returned_articles.intersection(gold_articles)
        or returned_chunks.intersection(mapped_gold_chunks)
    )


async def index_corpus(
    articles: list[ArticleSnapshot],
    config: ChunkConfiguration,
    repository: Repository,
    embedder,
    run_id: str,
) -> None:
    for article in articles:
        await measure_configuration_run(
            article,
            config,
            embedder,
            repository,
            f"{run_id}:{config.config_id}:index:{article.article_id}",
        )


def delete_non_corpus_runtime_rows(
    repository: Repository,
    original_ids: tuple[int, ...],
    corpus_ids: set[int],
    run_id: str,
) -> None:
    for article_id in original_ids:
        if article_id not in corpus_ids:
            repository.delete_article(article_id, f"{run_id}:isolate:{article_id}")


async def restore_runtime(
    repository: Repository,
    original: dict[int, ArticleSnapshot],
    published_ids: set[int],
    baseline: ChunkConfiguration,
    embedder,
    run_id: str,
) -> None:
    failed = False
    for article_id, snapshot in original.items():
        try:
            await measure_configuration_run(
                snapshot,
                baseline,
                embedder,
                repository,
                f"{run_id}:restore:{article_id}",
            )
        except Exception:
            failed = True
    for article_id in published_ids:
        if article_id in original:
            continue
        try:
            repository.delete_article(article_id, f"{run_id}:restore-delete:{article_id}")
        except Exception:
            failed = True
    if failed:
        raise RuntimeError("runtime restore failed")


async def start_api() -> asyncio.subprocess.Process:
    env = os.environ.copy()
    env["ARBW_SEARCH_LIMIT"] = str(PHASE3_RESULT_LIMIT)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "uvicorn",
        "arbw_poc.app:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(PHASE3_PORT),
        "--no-access-log",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )
    deadline = monotonic() + 30
    async with httpx.AsyncClient(timeout=2) as client:
        while monotonic() < deadline:
            if process.returncode is not None:
                raise RuntimeError("Phase 3 API process exited during startup")
            try:
                response = await client.get(f"http://127.0.0.1:{PHASE3_PORT}/health")
                if response.status_code == 200:
                    return process
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.25)
    process.terminate()
    await process.wait()
    raise RuntimeError("Phase 3 API did not become healthy")


async def stop_api(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    process.send_signal(signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), timeout=10)
    except TimeoutError:
        process.kill()
        await process.wait()


async def evaluate_candidate(
    dataset: dict,
    queries: list[dict],
    config: ChunkConfiguration,
    gold: dict[str, set[tuple[int, int]]],
    run_id: str,
) -> dict:
    process = await start_api()
    measured: list[float | None] = []
    quality_hits = 0
    per_query: list[dict] = []
    warmup_success = 0
    warmup_failure = 0
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{PHASE3_PORT}", timeout=30
        ) as client:
            for item in queries:
                response = await client.post(
                    "/search", json={"query": item["query"], "limit": 20}
                )
                if response.is_error:
                    warmup_failure += 1
                    continue
                validate_search_payload(response.json(), PHASE3_RESULT_LIMIT)
                warmup_success += 1

            for repeat in range(5):
                for item in queries:
                    response = await client.post(
                        "/search", json={"query": item["query"], "limit": 20}
                    )
                    if response.is_error:
                        measured.append(None)
                        if repeat == 0:
                            per_query.append({"id": item["id"], "top5_hit": False})
                        continue
                    payload = response.json()
                    validate_search_payload(payload, PHASE3_RESULT_LIMIT)
                    measured.append(float(payload["total_ms"]))
                    if repeat == 0:
                        hit = top5_matches_gold(item, payload, gold[item["id"]])
                        quality_hits += int(hit)
                        per_query.append({"id": item["id"], "top5_hit": hit})
    finally:
        await stop_api(process)

    return {
        "config_id": config.config_id,
        "result_limit": PHASE3_RESULT_LIMIT,
        "dataset_version": dataset["dataset_version"],
        "dataset_sha256": dataset["dataset_sha256"],
        "warmup": {
            "attempt_count": 20,
            "success_count": warmup_success,
            "failure_count": warmup_failure,
            "excluded_from_acceptance": True,
        },
        "quality": {
            "top5_hits": quality_hits,
            "query_count": 20,
            "pass": quality_hits >= 18,
            "queries": per_query,
        },
        "performance": summarize_performance(measured),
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
                        dataset, queries, config, gold, context["run_id"]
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
        "captured_at": datetime.now(timezone.utc).isoformat(),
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
            "captured_at": datetime.now(timezone.utc).isoformat(),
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
            "captured_at": datetime.now(timezone.utc).isoformat(),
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
