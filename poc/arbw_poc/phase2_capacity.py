"""Phase 2 DOPEN-01 storage measurement and 1,000 x 16k projection.

The approved tuning corpus supplies a fixed six-article sample. Each candidate is
chunked and embedded under the real fixed embedding condition, then written only
to PostgreSQL TEMP tables that mirror the production article/chunk storage and
HNSW index. Runtime ARBW article/chunk tables are never modified.

Evidence contains IDs, character/chunk counts and byte sizes only. Article text,
chunk text, vectors, credentials and the model digest stay inside the runtime.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from math import ceil
import json
from pathlib import Path
import shlex
import sys

import psycopg
from pgvector.psycopg import register_vector
from psycopg.types.json import Jsonb

from .chunk_tuning import (
    CAPACITY_ARTICLES,
    CAPACITY_CHARACTERS,
    ChunkConfiguration,
    configuration,
    measure_configuration,
)
from .config import get_settings
from .dataset import validate_dataset
from .embedding_client import EmbeddingClient, build_embedding_client
from .generation import validate_generation_condition
from .ingest import EMBEDDING_BATCH_SIZE
from .phase2_quality import selected_article_ids, snapshot_from_wordpress, validate_gold_bindings
from .text import chunk_text, extract_logical_blocks
from .wordpress import WordPressClient


CAPACITY_CONFIGURATIONS = (
    configuration(300, 0),
    configuration(300, 50),
    configuration(700, 0),
    configuration(700, 100),
)
REFERENCE_SOURCE_CHARACTERS = CAPACITY_ARTICLES * CAPACITY_CHARACTERS


@dataclass(frozen=True)
class EmbeddedArticle:
    article_id: int
    source_url: str
    title: str
    category_ids: tuple[int, ...]
    tag_ids: tuple[int, ...]
    modified_at: datetime
    fetched_at: datetime
    raw_html: str
    normalized: str
    logical_blocks: list[str]
    chunks: list
    vectors: list[list[float]]
    model_id: str
    model_revision: str
    dimensions: int


def project_capacity(config_id: str, measured: dict) -> dict:
    """Project measured physical storage to 1,000 articles x 16,000 chars.

    Variable article-table storage is scaled by source-character population.
    Article indexes are scaled by article rows. Chunk table/index storage is
    scaled by projected chunk rows. This avoids the old raw x1000 formula and
    keeps fixed-row index overhead separate from article text volume.
    """
    source_characters = measured["source_characters"]
    article_count = measured["article_count"]
    chunk_count = measured["chunk_count"]
    if source_characters <= 0 or article_count <= 0 or chunk_count <= 0:
        raise ValueError("capacity projection requires a non-empty measured corpus")

    character_scale = REFERENCE_SOURCE_CHARACTERS / source_characters
    article_scale = CAPACITY_ARTICLES / article_count
    projected_chunks = ceil(chunk_count * character_scale)
    chunk_row_scale = projected_chunks / chunk_count

    projected_article_table = ceil(measured["article_table_bytes"] * character_scale)
    projected_article_index = ceil(measured["article_index_bytes"] * article_scale)
    projected_chunk_table = ceil(measured["chunk_table_bytes"] * chunk_row_scale)
    projected_chunk_index = ceil(measured["chunk_index_bytes"] * chunk_row_scale)
    projected_total = (
        projected_article_table
        + projected_article_index
        + projected_chunk_table
        + projected_chunk_index
    )
    return {
        "config_id": config_id,
        "reference_articles": CAPACITY_ARTICLES,
        "reference_characters_per_article": CAPACITY_CHARACTERS,
        "reference_source_characters": REFERENCE_SOURCE_CHARACTERS,
        "measured_source_characters": source_characters,
        "measured_article_count": article_count,
        "projected_chunk_count": projected_chunks,
        "projected_embedding_count": ceil(measured["embedding_count"] * character_scale),
        "projected_article_table_bytes": projected_article_table,
        "projected_article_index_bytes": projected_article_index,
        "projected_chunk_table_bytes": projected_chunk_table,
        "projected_chunk_index_bytes": projected_chunk_index,
        "projected_total_bytes": projected_total,
        "projection_method": (
            "article-table by source chars; article-index by article rows; "
            "chunk table/index by projected chunk rows"
        ),
    }


def long_article_record(
    *, article_id: int, source_characters: int, chunk_count: int, duplicated_characters: int
) -> dict:
    return {
        "article_id": article_id,
        "source_characters": source_characters,
        "chunk_count": chunk_count,
        "overlap_duplicated_characters": duplicated_characters,
    }


def load_capacity_queries(dataset: dict) -> list[dict]:
    return validate_dataset(dataset, expected_kind="tuning")


def normalize_article(article) -> tuple[str, list[str]]:
    blocks = extract_logical_blocks(article.raw_html)
    return "\n\n".join(blocks), blocks


async def embed_article(
    article,
    config: ChunkConfiguration,
    embedder: EmbeddingClient,
    request_prefix: str,
) -> EmbeddedArticle:
    normalized, logical_blocks = normalize_article(article)
    chunks = chunk_text(normalized, config.chunk_size, config.chunk_overlap)
    if not chunks:
        raise ValueError("capacity article produced no chunks")

    vectors: list[list[float]] = []
    model_id = ""
    model_revision = ""
    dimensions = 0
    for start in range(0, len(chunks), EMBEDDING_BATCH_SIZE):
        batch = chunks[start : start + EMBEDDING_BATCH_SIZE]
        response = await embedder.embed(
            [chunk.content for chunk in batch],
            "document",
            f"{request_prefix}:{article.article_id}:{start}",
        )
        validate_generation_condition(
            response.model_id, response.model_revision, response.dimensions
        )
        if len(response.vectors) != len(batch):
            raise ValueError("embedding returned an unexpected vector count")
        vectors.extend(response.vectors)
        model_id = response.model_id
        model_revision = response.model_revision
        dimensions = response.dimensions

    return EmbeddedArticle(
        article_id=article.article_id,
        source_url=article.source_url,
        title=article.title,
        category_ids=article.category_ids,
        tag_ids=article.tag_ids,
        modified_at=article.modified_at,
        fetched_at=article.fetched_at,
        raw_html=article.raw_html,
        normalized=normalized,
        logical_blocks=logical_blocks,
        chunks=chunks,
        vectors=vectors,
        model_id=model_id,
        model_revision=model_revision,
        dimensions=dimensions,
    )


def measure_shadow_storage(dsn: str, articles: list[EmbeddedArticle]) -> dict:
    """Measure real physical bytes in transaction-local production-shaped tables.

    pg_table_size includes TOAST, which matters for 1024-dimensional vectors.
    Table and index bytes are kept separate so their projection drivers differ.
    """
    with psycopg.connect(dsn) as connection:
        register_vector(connection)
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TEMP TABLE phase2_capacity_articles (
                    article_id bigint PRIMARY KEY,
                    source_url text NOT NULL,
                    title text NOT NULL,
                    category_ids bigint[] NOT NULL,
                    tag_ids bigint[] NOT NULL,
                    modified_at timestamptz NOT NULL,
                    content_hash char(64) NOT NULL,
                    raw_html text NOT NULL,
                    normalized_content text NOT NULL,
                    logical_blocks jsonb NOT NULL,
                    fetched_at timestamptz NOT NULL
                ) ON COMMIT DROP
                """
            )
            cursor.execute(
                """
                CREATE TEMP TABLE phase2_capacity_chunks (
                    article_id bigint NOT NULL,
                    chunk_index integer NOT NULL,
                    start_offset integer NOT NULL,
                    end_offset integer NOT NULL,
                    content text NOT NULL,
                    content_hash char(64) NOT NULL,
                    model_id text NOT NULL,
                    model_revision char(64) NOT NULL,
                    embedding vector(1024) NOT NULL,
                    PRIMARY KEY (article_id, chunk_index, model_revision)
                ) ON COMMIT DROP
                """
            )
            cursor.execute(
                "CREATE INDEX phase2_capacity_hnsw "
                "ON phase2_capacity_chunks USING hnsw (embedding vector_cosine_ops)"
            )

            for article in articles:
                cursor.execute(
                    """
                    INSERT INTO phase2_capacity_articles VALUES
                    (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        article.article_id,
                        article.source_url,
                        article.title,
                        list(article.category_ids),
                        list(article.tag_ids),
                        article.modified_at,
                        sha256(article.raw_html.encode("utf-8")).hexdigest(),
                        article.raw_html,
                        article.normalized,
                        Jsonb(article.logical_blocks),
                        article.fetched_at,
                    ),
                )
                cursor.executemany(
                    """
                    INSERT INTO phase2_capacity_chunks VALUES
                    (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    [
                        (
                            article.article_id,
                            chunk.index,
                            chunk.start_offset,
                            chunk.end_offset,
                            chunk.content,
                            chunk.content_hash,
                            article.model_id,
                            article.model_revision,
                            vector,
                        )
                        for chunk, vector in zip(article.chunks, article.vectors, strict=True)
                    ],
                )

            cursor.execute(
                """
                SELECT
                    pg_table_size('phase2_capacity_articles'::regclass),
                    pg_indexes_size('phase2_capacity_articles'::regclass),
                    pg_total_relation_size('phase2_capacity_articles'::regclass),
                    pg_table_size('phase2_capacity_chunks'::regclass),
                    pg_indexes_size('phase2_capacity_chunks'::regclass),
                    pg_total_relation_size('phase2_capacity_chunks'::regclass)
                """
            )
            (
                article_table,
                article_indexes,
                article_total,
                chunk_table,
                chunk_indexes,
                chunk_total,
            ) = cursor.fetchone()

    return {
        "article_table_bytes": int(article_table),
        "article_index_bytes": int(article_indexes),
        "article_total_bytes": int(article_total),
        "chunk_table_bytes": int(chunk_table),
        "chunk_index_bytes": int(chunk_indexes),
        "chunk_total_bytes": int(chunk_total),
    }


def safe_structural_measurement(article, config: ChunkConfiguration) -> dict:
    normalized, _blocks = normalize_article(article)
    return measure_configuration(normalized, config)


async def fetch_published_snapshots(settings) -> list:
    if settings.wordpress_base_url is None:
        raise ValueError("WordPress base URL is not configured")
    client = WordPressClient(
        str(settings.wordpress_base_url),
        settings.wordpress_username,
        settings.wordpress_app_password,
        timeout_seconds=settings.wordpress_timeout_seconds,
    )
    return [snapshot_from_wordpress(article) for article in await client.fetch_published(100)]


async def measure_candidate(
    config: ChunkConfiguration,
    sample_articles: list,
    long_articles: list,
    embedder: EmbeddingClient,
    dsn: str,
    run_id: str,
) -> dict:
    structural = [safe_structural_measurement(article, config) for article in sample_articles]
    embedded = [
        await embed_article(article, config, embedder, f"{run_id}:{config.config_id}")
        for article in sample_articles
    ]
    storage = measure_shadow_storage(dsn, embedded)
    measured = {
        "source_characters": sum(row["source_characters"] for row in structural),
        "article_count": len(structural),
        "chunk_count": sum(row["chunk_count"] for row in structural),
        "embedding_count": sum(row["embedding_count"] for row in structural),
        **storage,
    }

    long_rows = []
    for article in long_articles:
        row = safe_structural_measurement(article, config)
        long_rows.append(
            long_article_record(
                article_id=article.article_id,
                source_characters=row["source_characters"],
                chunk_count=row["chunk_count"],
                duplicated_characters=row["overlap_duplicated_characters"],
            )
        )

    return {
        "config_id": config.config_id,
        "sample_article_count": len(structural),
        "source_characters": measured["source_characters"],
        "chunk_count": measured["chunk_count"],
        "embedding_count": measured["embedding_count"],
        "overlap_duplicated_characters": sum(
            row["overlap_duplicated_characters"] for row in structural
        ),
        **storage,
        "projection": project_capacity(config.config_id, measured),
        "long_articles": long_rows,
    }


async def run_capacity(dataset: dict, context: dict) -> dict:
    queries = load_capacity_queries(dataset)
    settings = get_settings()
    selected_ids = selected_article_ids(queries)

    published = await fetch_published_snapshots(settings)
    by_id = {article.article_id: article for article in published}
    missing = [article_id for article_id in selected_ids if article_id not in by_id]
    if missing:
        raise ValueError(f"selected published article count missing: {len(missing)}")
    sample_articles = [by_id[article_id] for article_id in selected_ids]

    baseline = configuration(settings.chunk_size, settings.chunk_overlap)
    validate_gold_bindings(sample_articles, queries, baseline)

    long_articles = []
    for article in published:
        normalized, _blocks = normalize_article(article)
        if len(normalized) > CAPACITY_CHARACTERS:
            long_articles.append(article)

    embedder = build_embedding_client(settings)
    candidates = [
        await measure_candidate(
            config,
            sample_articles,
            long_articles,
            embedder,
            settings.database_dsn,
            context["run_id"],
        )
        for config in CAPACITY_CONFIGURATIONS
    ]

    return {
        "run_id": context["run_id"],
        "target_git_commit": context["target_git_commit"],
        "config_id": "phase2-capacity",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": context["execution_command"],
        "exit_code": 0,
        "vm_state": context["vm_state"],
        "status": "ok",
        "dataset_version": dataset["dataset_version"],
        "dataset_sha256": dataset["dataset_sha256"],
        "candidate_count": len(candidates),
        "sample_article_count": len(sample_articles),
        "published_article_count": len(published),
        "long_article_count": len(long_articles),
        "candidates": candidates,
        "runtime_database_modified": False,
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
        result = asyncio.run(run_capacity(dataset, context))
    except Exception as exc:
        result = {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase2-capacity",
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "execution_command": context["execution_command"],
            "exit_code": 1,
            "vm_state": context["vm_state"],
            "status": "error",
            "error_type": type(exc).__name__,
        }
        exit_code = 1
    else:
        exit_code = 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PHASE2_CAPACITY={result['status']} run_id={context['run_id']}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
