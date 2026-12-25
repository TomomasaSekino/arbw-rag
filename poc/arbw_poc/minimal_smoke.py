"""Diagnostic minimal-path smoke for one published WordPress article.

Confirms only the WordPress REST API -> normalize -> chunk -> single embedding
boundary:

1. fetch one published article over the REST API
2. normalize it into logical blocks
3. generate chunks
4. record how many chunks were produced
5. embed the first chunk only
6. validate the fixed generation condition for that one vector

It deliberately does NOT embed every chunk and does NOT write to the database,
so it stays a diagnostic. The production ingest path in arbw_poc.ingest is
unchanged and remains the real ingestion route.
"""
import argparse
import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import shlex
import sys
from time import perf_counter
import uuid

from .config import Settings, get_settings
from .embedding_client import EmbeddingClient, build_embedding_client
from .generation import validate_generation_condition
from .ingest import (
    STAGE_CONFIGURATION,
    STAGE_EMBEDDING,
    STAGE_WORDPRESS_FETCH,
    IngestStageError,
    resolve_failure,
)
from .text import Chunk, chunk_text, extract_logical_blocks
from .trace import trace_event
from .wordpress import WordPressArticle, WordPressClient


EMBEDDED_CHUNK_COUNT = 1


@dataclass(frozen=True)
class MinimalSmokeContext:
    run_id: str
    target_git_commit: str
    config_id: str
    execution_command: str
    vm_state: dict[str, str]


def article_chunks(article: WordPressArticle, settings: Settings) -> list[Chunk]:
    normalized = "\n\n".join(extract_logical_blocks(article.content_html))
    return chunk_text(normalized, settings.chunk_size, settings.chunk_overlap)


async def run_minimal_smoke(
    article: WordPressArticle,
    embedder: EmbeddingClient,
    settings: Settings,
    context: MinimalSmokeContext,
) -> dict:
    started = perf_counter()
    request_id = f"{context.run_id}:{article.article_id}"
    chunks = article_chunks(article, settings)
    if not chunks:
        raise IngestStageError(
            STAGE_WORDPRESS_FETCH, ValueError("article produced no searchable chunks")
        )

    trace_event(request_id, "minimal_smoke_embedding_started", article_id=article.article_id)
    try:
        response = await embedder.embed(
            [chunks[0].content], "document", request_id
        )
    except Exception as exc:
        raise IngestStageError(STAGE_EMBEDDING, exc) from exc
    try:
        validate_generation_condition(
            response.model_id, response.model_revision, response.dimensions
        )
    except Exception as exc:
        raise IngestStageError(STAGE_EMBEDDING, exc) from exc
    if len(response.vectors) != EMBEDDED_CHUNK_COUNT:
        raise IngestStageError(
            STAGE_EMBEDDING, ValueError("minimal smoke expects exactly one vector")
        )
    trace_event(request_id, "minimal_smoke_embedding_completed", article_id=article.article_id)

    return {
        "run_id": context.run_id,
        "target_git_commit": context.target_git_commit,
        "config_id": context.config_id,
        "captured_at": article.fetched_at.isoformat(),
        "execution_command": context.execution_command,
        "exit_code": 0,
        "vm_state": context.vm_state,
        "status": "ok",
        "article_id": article.article_id,
        "chunk_count": len(chunks),
        "embedded_chunk_count": EMBEDDED_CHUNK_COUNT,
        "embedding_dimensions": response.dimensions,
        "model_id": response.model_id,
        "model_revision": response.model_revision,
        "embedding_latency_ms": round(response.latency_ms, 3),
        "total_latency_ms": round((perf_counter() - started) * 1000, 3),
    }


async def run(evidence_path: Path | None, context: MinimalSmokeContext) -> dict:
    try:
        settings = get_settings()
        if settings.wordpress_base_url is None:
            raise RuntimeError("ARBW_WORDPRESS_BASE_URL is required")
    except Exception as exc:
        raise IngestStageError(STAGE_CONFIGURATION, exc) from exc
    wordpress = WordPressClient(
        str(settings.wordpress_base_url),
        settings.wordpress_username,
        settings.wordpress_app_password,
        timeout_seconds=settings.wordpress_timeout_seconds,
    )
    embedder = build_embedding_client(settings)
    try:
        articles = await wordpress.fetch_published(1)
    except Exception as exc:
        raise IngestStageError(STAGE_WORDPRESS_FETCH, exc) from exc
    if not articles:
        raise IngestStageError(
            STAGE_WORDPRESS_FETCH, ValueError("no published article was returned")
        )

    evidence = await run_minimal_smoke(articles[0], embedder, settings, context)
    if evidence_path:
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--config-id", required=True)
    parser.add_argument("--vm-state", type=Path, required=True)
    args = parser.parse_args()
    context = MinimalSmokeContext(
        run_id=args.run_id or str(uuid.uuid4()),
        target_git_commit=args.target_git_commit,
        config_id=args.config_id,
        execution_command=shlex.join(sys.argv),
        vm_state=json.loads(args.vm_state.read_text(encoding="utf-8")),
    )
    try:
        result = asyncio.run(run(args.evidence, context))
    except Exception as exc:
        failure_stage, cause = resolve_failure(exc)
        failure = {
            "run_id": context.run_id,
            "target_git_commit": context.target_git_commit,
            "config_id": context.config_id,
            "captured_at": None,
            "execution_command": context.execution_command,
            "exit_code": 1,
            "vm_state": context.vm_state,
            "status": "error",
            "error_type": type(cause).__name__,
            "failure_stage": failure_stage,
        }
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(
            json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps({"status": "error", "run_id": context.run_id}))
        return 1
    print(json.dumps({"status": result["status"], "run_id": context.run_id}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
