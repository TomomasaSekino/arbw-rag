"""Phase 2 DOPEN-01 tuning quality comparison.

The approved tuning6 dataset is used only after creator/reviewer/Human approval.
Each already performance-measured chunk candidate indexes the same six selected
real WordPress articles, then the same six queries are searched at Top-5.

Phase 2 compares configurations by gold_article_ids. Baseline gold chunk indices
are intentionally not used as the primary key because chunk indices change with
the configuration under test.

Evidence contains IDs, counts and hit booleans only. Query text, article/chunk
text, embeddings and model digest never leave the runtime data boundary.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import sys

from .chunk_tuning import ChunkConfiguration, configuration
from .config import get_settings
from .dataset import validate_dataset
from .embedding_client import EmbeddingClient, build_embedding_client
from .generation import validate_generation_condition
from .phase2_runner import (
    ArticleSnapshot,
    gold_scaffold,
    load_article_snapshot,
    measure_configuration_run,
)
from .repository import Repository, SearchHit
from .wordpress import WordPressArticle, WordPressClient


QUALITY_CONFIGURATIONS = (
    configuration(300, 0),
    configuration(300, 50),
    configuration(700, 0),
    configuration(700, 100),
)
TOP_K = 5
RESTORE_NOT_REQUIRED = "not_required"
RESTORE_COMPLETED = "restored"
RESTORE_FAILED = "restore_failed"


class QualityRunError(RuntimeError):
    def __init__(self, stage: str, cause: BaseException, restore_status: str) -> None:
        super().__init__(stage)
        self.stage = stage
        self.cause = cause
        self.restore_status = restore_status


def load_quality_queries(dataset: dict) -> list[dict]:
    return validate_dataset(dataset, expected_kind="tuning")


def selected_article_ids(queries: list[dict]) -> tuple[int, ...]:
    return tuple(sorted({article_id for item in queries for article_id in item["gold_article_ids"]}))


def score_query(item: dict, hits: list[SearchHit]) -> dict:
    gold = set(item["gold_article_ids"])
    top = hits[:TOP_K]
    top_ids = [row.article_id for row in top]
    top1 = top_ids[0] if top_ids else None
    return {
        "id": item["id"],
        "top1_hit": top1 in gold if top1 is not None else False,
        "top5_hit": any(article_id in gold for article_id in top_ids),
        "top1_article_id": top1,
        "top5_article_ids": top_ids,
    }


def snapshot_from_wordpress(article: WordPressArticle) -> ArticleSnapshot:
    return ArticleSnapshot(
        article_id=article.article_id,
        source_url=article.url,
        title=article.title_html,
        category_ids=article.category_ids,
        tag_ids=article.tag_ids,
        modified_at=article.modified_at,
        fetched_at=article.fetched_at,
        raw_html=article.content_html,
    )


def capture_original_snapshots(dsn: str, article_ids: tuple[int, ...]) -> dict[int, ArticleSnapshot]:
    snapshots: dict[int, ArticleSnapshot] = {}
    for article_id in article_ids:
        try:
            snapshots[article_id] = load_article_snapshot(dsn, article_id)
        except ValueError:
            continue
    return snapshots


async def fetch_selected_articles(settings, article_ids: tuple[int, ...]) -> list[ArticleSnapshot]:
    if settings.wordpress_base_url is None:
        raise ValueError("WordPress base URL is not configured")
    client = WordPressClient(
        str(settings.wordpress_base_url),
        settings.wordpress_username,
        settings.wordpress_app_password,
        timeout_seconds=settings.wordpress_timeout_seconds,
    )
    published = await client.fetch_published(100)
    by_id = {article.article_id: article for article in published}
    missing = [article_id for article_id in article_ids if article_id not in by_id]
    if missing:
        raise ValueError(f"selected published article count missing: {len(missing)}")
    return [snapshot_from_wordpress(by_id[article_id]) for article_id in article_ids]


def validate_gold_bindings(
    articles: list[ArticleSnapshot], queries: list[dict], baseline: ChunkConfiguration
) -> None:
    """Stop before search if the approved Gold no longer binds to live content."""
    by_id = {article.article_id: article for article in articles}
    scaffold_by_id = {
        article_id: {
            row["chunk_index"]: row["chunk_sha256"]
            for row in gold_scaffold(article, baseline)["chunks"]
        }
        for article_id, article in by_id.items()
    }
    for item in queries:
        for gold in item["gold_chunks"]:
            article_id = gold["article_id"]
            if article_id not in scaffold_by_id:
                raise ValueError("approved gold article is absent from the fixed tuning corpus")
            if scaffold_by_id[article_id].get(gold["chunk_index"]) != gold["chunk_sha256"]:
                raise ValueError("approved Gold no longer matches the runtime baseline article snapshot")


async def evaluate_configuration(
    config: ChunkConfiguration,
    articles: list[ArticleSnapshot],
    queries: list[dict],
    embedder: EmbeddingClient,
    repository: Repository,
    run_id: str,
) -> dict:
    corpus_ids = tuple(article.article_id for article in articles)
    for article in articles:
        await measure_configuration_run(
            article,
            config,
            embedder,
            repository,
            f"{run_id}:{config.config_id}:index:{article.article_id}",
        )

    records = []
    for item in queries:
        request_id = f"{run_id}:{config.config_id}:query:{item['id']}"
        response = await embedder.embed([item["query"]], "query", request_id)
        validate_generation_condition(
            response.model_id, response.model_revision, response.dimensions
        )
        hits = repository.search_subset(
            response.vectors[0],
            TOP_K,
            response.model_id,
            response.model_revision,
            response.dimensions,
            corpus_ids,
            request_id,
        )
        records.append(score_query(item, hits))

    return {
        "config_id": config.config_id,
        "indexed_article_count": len(articles),
        "query_count": len(records),
        "top1_hits": sum(record["top1_hit"] for record in records),
        "top5_hits": sum(record["top5_hit"] for record in records),
        "queries": records,
    }


async def restore_runtime_state(
    original: dict[int, ArticleSnapshot],
    selected_ids: tuple[int, ...],
    baseline: ChunkConfiguration,
    embedder: EmbeddingClient,
    repository: Repository,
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

    for article_id in selected_ids:
        if article_id in original:
            continue
        try:
            repository.delete_article(article_id, f"{run_id}:restore-delete:{article_id}")
        except Exception:
            failed = True
    if failed:
        raise RuntimeError("runtime restore failed")


async def run_quality(dataset: dict, context: dict) -> dict:
    try:
        queries = load_quality_queries(dataset)
        settings = get_settings()
        selected_ids = selected_article_ids(queries)
        original = capture_original_snapshots(settings.database_dsn, selected_ids)
        articles = await fetch_selected_articles(settings, selected_ids)
        baseline = configuration(settings.chunk_size, settings.chunk_overlap)
        validate_gold_bindings(articles, queries, baseline)
        embedder = build_embedding_client(settings)
        repository = Repository(settings.database_dsn)
    except Exception as exc:
        raise QualityRunError("configuration", exc, RESTORE_NOT_REQUIRED) from exc

    primary: tuple[str, BaseException] | None = None
    candidates: list[dict] = []
    try:
        for config in QUALITY_CONFIGURATIONS:
            try:
                candidates.append(
                    await evaluate_configuration(
                        config, articles, queries, embedder, repository, context["run_id"]
                    )
                )
            except Exception as exc:
                primary = ("quality", exc)
                break
    finally:
        try:
            await restore_runtime_state(
                original,
                selected_ids,
                baseline,
                embedder,
                repository,
                context["run_id"],
            )
        except Exception as restore_exc:
            if primary is None:
                raise QualityRunError("restore", restore_exc, RESTORE_FAILED) from restore_exc
            raise QualityRunError(primary[0], primary[1], RESTORE_FAILED) from primary[1]

    if primary is not None:
        raise QualityRunError(primary[0], primary[1], RESTORE_COMPLETED) from primary[1]

    return {
        "run_id": context["run_id"],
        "target_git_commit": context["target_git_commit"],
        "config_id": "phase2-tuning-quality",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": context["execution_command"],
        "exit_code": 0,
        "vm_state": context["vm_state"],
        "status": "ok",
        "dataset_version": dataset["dataset_version"],
        "dataset_sha256": dataset["dataset_sha256"],
        "candidate_count": len(candidates),
        "selected_article_count": len(selected_ids),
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
        result = asyncio.run(run_quality(dataset, context))
    except QualityRunError as exc:
        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase2-tuning-quality",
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
    else:
        exit_code = 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PHASE2_TUNING_QUALITY={result['status']} run_id={context['run_id']}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
