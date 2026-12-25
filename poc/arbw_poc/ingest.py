import argparse
import asyncio
from dataclasses import dataclass
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import shlex
import sys
from time import perf_counter
import uuid

from bs4 import BeautifulSoup

from .config import Settings, get_settings
from .embedding_client import EmbeddingClient, build_embedding_client
from .generation import GenerationConditionMismatch, validate_generation_condition
from .repository import Repository
from .text import chunk_text, extract_logical_blocks
from .trace import trace_event, trace_warning
from .wordpress import WordPressArticle, WordPressClient


# Chunks are embedded a bounded batch at a time rather than all at once. A single
# chunk measured ~5.24s on the 2 vCPU arbw-poc VM (run 34060748563), so a whole
# article cannot fit in one request within the embedding timeout.
EMBEDDING_BATCH_SIZE = 1

# An article that produces an unusually large number of chunks is recorded and
# then ingested anyway. This is an observation threshold, not a cap: it must not
# reject an article. The initial value is provisional and is expected to be
# revisited once Phase 2 has compared the chunk configurations.
CHUNK_COUNT_WARNING_THRESHOLD = 100

STAGE_CONFIGURATION = "configuration"
STAGE_WORDPRESS_FETCH = "wordpress_fetch"
STAGE_EMBEDDING = "embedding"
STAGE_REPOSITORY = "repository"
STAGE_UNKNOWN = "unknown"

# Fixed, non-sensitive labels. They name the pipeline stage that failed so that
# two failures sharing an error_type (a WordPress ReadTimeout and an Embedding
# ReadTimeout) stay distinguishable without recording any exception message.
FAILURE_STAGES = frozenset(
    {
        STAGE_CONFIGURATION,
        STAGE_WORDPRESS_FETCH,
        STAGE_EMBEDDING,
        STAGE_REPOSITORY,
        STAGE_UNKNOWN,
    }
)


class IngestStageError(Exception):
    """Carries the failing stage without carrying the exception message."""

    def __init__(self, stage: str, cause: BaseException) -> None:
        super().__init__(stage)
        self.stage = stage
        self.cause = cause


def resolve_failure(exc: BaseException) -> tuple[str, BaseException]:
    if isinstance(exc, IngestStageError):
        return exc.stage, exc.cause
    if isinstance(exc, GenerationConditionMismatch):
        return STAGE_EMBEDDING, exc
    return STAGE_UNKNOWN, exc


def check_chunk_count(
    chunk_count: int,
    article_id: int,
    request_id: str,
    threshold: int = CHUNK_COUNT_WARNING_THRESHOLD,
) -> bool:
    """Stop on an unusable article, warn on an unusually large one.

    Zero chunks is an error because there is nothing to embed. Above the
    threshold ingest continues and only records the counts, so the threshold can
    be retuned later without changing what ingest accepts.
    """
    if chunk_count == 0:
        raise ValueError("article produced no searchable chunks")
    if chunk_count > threshold:
        trace_warning(
            request_id,
            "ingest_chunk_count_above_threshold",
            article_id=article_id,
            chunk_count=chunk_count,
            warning_threshold=threshold,
        )
        return True
    return False


@dataclass(frozen=True)
class EvidenceContext:
    run_id: str
    target_git_commit: str
    config_id: str
    execution_command: str
    vm_state: dict[str, str]


async def ingest_article(
    article: WordPressArticle,
    embedder: EmbeddingClient,
    repository: Repository,
    settings: Settings,
    request_id: str,
) -> dict:
    started = perf_counter()
    logical_blocks = extract_logical_blocks(article.content_html)
    normalized = "\n\n".join(logical_blocks)
    title = unescape(BeautifulSoup(article.title_html, "html.parser").get_text(" ", strip=True))
    chunks = chunk_text(normalized, settings.chunk_size, settings.chunk_overlap)
    check_chunk_count(len(chunks), article.article_id, request_id)
    trace_event(request_id, "ingest_embedding_started", article_id=article.article_id)
    vectors: list[list[float]] = []
    embedding_latency_ms = 0.0
    model_id = ""
    model_revision = ""
    dimensions = 0
    for start in range(0, len(chunks), EMBEDDING_BATCH_SIZE):
        batch = chunks[start : start + EMBEDDING_BATCH_SIZE]
        try:
            response = await embedder.embed(
                [chunk.content for chunk in batch], "document", request_id
            )
        except Exception as exc:
            raise IngestStageError(STAGE_EMBEDDING, exc) from exc
        validate_generation_condition(
            response.model_id, response.model_revision, response.dimensions
        )
        if len(response.vectors) != len(batch):
            raise IngestStageError(
                STAGE_EMBEDDING, ValueError("embedding returned an unexpected vector count")
            )
        vectors.extend(response.vectors)
        embedding_latency_ms += response.latency_ms
        model_id = response.model_id
        model_revision = response.model_revision
        dimensions = response.dimensions
    trace_event(request_id, "ingest_embedding_completed", article_id=article.article_id)
    try:
        repository.replace_article(
            article.article_id,
            article.url,
            title,
            article.category_ids,
            article.tag_ids,
            article.modified_at,
            article.fetched_at,
            article.content_html,
            normalized,
            logical_blocks,
            chunks,
            vectors,
            model_id,
            model_revision,
            dimensions,
            request_id,
        )
    except Exception as exc:
        raise IngestStageError(STAGE_REPOSITORY, exc) from exc
    return {
        "article_id": article.article_id,
        "url": article.url,
        "title": title,
        "categories": list(article.category_ids),
        "tags": list(article.tag_ids),
        "modified_at": article.modified_at.isoformat(),
        "fetched_at": article.fetched_at.isoformat(),
        "body_sha256": sha256(article.content_html.encode("utf-8")).hexdigest(),
        "chunk_count": len(chunks),
        "embedding_latency_ms": round(embedding_latency_ms, 3),
        "total_latency_ms": round((perf_counter() - started) * 1000, 3),
        "model_id": model_id,
        "model_revision": model_revision,
        "dimensions": dimensions,
    }


async def run(limit: int, evidence_path: Path | None, context: EvidenceContext) -> dict:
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
    repository = Repository(settings.database_dsn)
    try:
        articles = await wordpress.fetch_published(limit)
    except Exception as exc:
        raise IngestStageError(STAGE_WORDPRESS_FETCH, exc) from exc
    records = []
    for article in articles:
        request_id = f"{context.run_id}:{article.article_id}"
        records.append(
            await ingest_article(article, embedder, repository, settings, request_id)
        )
    evidence = {
        "run_id": context.run_id,
        "target_git_commit": context.target_git_commit,
        "config_id": context.config_id,
        "captured_at": max((row["fetched_at"] for row in records), default=None),
        "execution_command": context.execution_command,
        "exit_code": 0,
        "vm_state": context.vm_state,
        "status": "ok",
        "article_count": len(records),
        "articles": records,
    }
    if evidence_path:
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--config-id", required=True)
    parser.add_argument("--vm-state", type=Path, required=True)
    args = parser.parse_args()
    context = EvidenceContext(
        run_id=args.run_id or str(uuid.uuid4()),
        target_git_commit=args.target_git_commit,
        config_id=args.config_id,
        execution_command=shlex.join(sys.argv),
        vm_state=json.loads(args.vm_state.read_text(encoding="utf-8")),
    )
    try:
        result = asyncio.run(run(args.limit, args.evidence, context))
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
        args.evidence.write_text(json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"status": "error", "run_id": context.run_id}))
        return 1
    print(json.dumps({"status": result["status"], "run_id": context.run_id}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
