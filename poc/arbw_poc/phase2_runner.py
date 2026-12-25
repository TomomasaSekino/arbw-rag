"""Phase 2 step 5: real-machine measurement of the DOPEN-01 candidates.

Each candidate re-chunks the same stored article snapshot, embeds every chunk
through the real Embedding service and writes to pgvector. The article is timed
as a single wall-clock interval, from just before the first embedding request to
the end of the index insertion, so the NFR-PERF-03 30-second condition is judged
on what the article actually took rather than on a sum of parts.

runtime.env is read inside the guest to load the configuration. It is never
modified, and neither its contents nor any secret value reaches stdout, stderr,
the evidence or GitHub.

Quality comparison between configurations is keyed on gold_article_ids. Chunk
indices move when the chunk size or overlap changes, so gold_chunks cannot be
the primary key across configurations; the dataset still carries them, and this
module can emit the chunk identity a configuration produces so they can be
filled in from the real article.

Only counts, sizes and timings leave this module. Article text, chunk text and
vectors never reach the evidence.
"""
import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import sys
from time import perf_counter
import uuid

import psycopg

from .chunk_tuning import ChunkConfiguration, build_configurations, configuration
from .config import get_settings
from .embedding_client import EmbeddingClient, build_embedding_client
from .generation import validate_generation_condition
from .ingest import (
    EMBEDDING_BATCH_SIZE,
    STAGE_CONFIGURATION,
    STAGE_EMBEDDING,
    STAGE_REPOSITORY,
    IngestStageError,
    check_chunk_count,
    resolve_failure,
)
from .repository import Repository
from .text import chunk_text, extract_logical_blocks
from .trace import trace_event


# NFR-PERF-03: one article must complete embedding and indexing within 30s.
ARTICLE_BUDGET_MS = 30_000


def within_article_budget(total_ms: float) -> bool:
    """The 30 second boundary is inclusive."""
    return total_ms <= ARTICLE_BUDGET_MS


# Chunk indices differ between configurations, so article-level gold is the only
# configuration-independent comparison key for Phase 2.
PRIMARY_GOLD_FIELD = "gold_article_ids"
CHUNK_GOLD_IS_CONFIGURATION_DEPENDENT = True

# Fixed, non-sensitive labels for what became of the runtime index. Shared with
# arbw_poc.migration_batch so both entry points describe a restore the same way.
# They never carry an exception message.
RESTORE_NOT_REQUIRED = "not_required"
RESTORE_COMPLETED = "restored"
RESTORE_FAILED = "restore_failed"
RESTORE_STATUSES = frozenset({RESTORE_NOT_REQUIRED, RESTORE_COMPLETED, RESTORE_FAILED})

# What the standalone run adds on top of the candidate comparison: which
# configuration the database was left holding, and how it got there.
END_STATE_FIELDS = ("end_state_configuration", "restore_status", "restore")

# What the baseline rewrite reports. The configuration it used is named once, at
# the top of the evidence, so it is not repeated here.
RESTORE_FIELDS = (
    "chunk_count",
    "embedding_total_ms",
    "repository_write_ms",
    "total_ms",
    "within_article_budget",
)

EVIDENCE_FIELDS = frozenset(
    {
        "run_id",
        "target_git_commit",
        "config_id",
        "captured_at",
        "execution_command",
        "exit_code",
        "vm_state",
        "status",
        "article_id",
        "configuration_count",
        "configurations",
        "final_configuration",
        "article_budget_ms",
        "end_state_configuration",
        "restore_status",
        "restore",
    }
)


@dataclass(frozen=True)
class ArticleSnapshot:
    article_id: int
    source_url: str
    title: str
    category_ids: tuple[int, ...]
    tag_ids: tuple[int, ...]
    modified_at: datetime
    fetched_at: datetime
    raw_html: str

    def normalized(self) -> tuple[str, list[str]]:
        blocks = extract_logical_blocks(self.raw_html)
        return "\n\n".join(blocks), blocks


class Phase2StageError(IngestStageError):
    """A failed measurement, plus what became of the runtime index.

    Subclasses IngestStageError so resolve_failure keeps reporting the stage and
    cause that actually stopped the run: a cleanup that also fails must never
    stand in for the failure it was cleaning up after. The restore outcome
    travels beside it as a fixed label.
    """

    def __init__(self, stage: str, cause: BaseException, restore_status: str) -> None:
        super().__init__(stage, cause)
        self.restore_status = restore_status


def failure_report(exc: BaseException) -> dict:
    """The safe failure fields: stage labels, never an exception message."""
    stage, cause = resolve_failure(exc)
    restore_status = RESTORE_NOT_REQUIRED
    if isinstance(exc, Phase2StageError):
        restore_status = exc.restore_status
    return {
        "error_type": type(cause).__name__,
        "failure_stage": stage,
        "restore_status": restore_status,
    }


def end_state(
    baseline: ChunkConfiguration, measurement: dict, restore_status: str
) -> dict:
    """What the database was left holding, kept apart from the candidates.

    final_configuration keeps its established meaning - the last candidate that
    was measured - so the configuration actually left in the index is reported
    under its own name and cannot be read as the winner of the comparison.
    """
    return {
        "end_state_configuration": baseline.config_id,
        "restore_status": restore_status,
        "restore": {field: measurement[field] for field in RESTORE_FIELDS},
    }


@dataclass(frozen=True)
class Phase2Context:
    run_id: str
    target_git_commit: str
    execution_command: str
    vm_state: dict[str, str]


def load_article_snapshot(dsn: str, article_id: int | None = None) -> ArticleSnapshot:
    """Read one stored article. Every configuration re-chunks this same snapshot."""
    columns = (
        "article_id, source_url, title, category_ids, tag_ids, "
        "modified_at, fetched_at, raw_html"
    )
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor:
        if article_id is None:
            cursor.execute(
                f"SELECT {columns} FROM articles ORDER BY fetched_at DESC LIMIT 1"
            )
        else:
            cursor.execute(
                f"SELECT {columns} FROM articles WHERE article_id = %s", (article_id,)
            )
        row = cursor.fetchone()
    if row is None:
        raise ValueError("no ingested article is available for the Phase 2 measurement")
    return ArticleSnapshot(
        article_id=int(row[0]),
        source_url=str(row[1]),
        title=str(row[2]),
        category_ids=tuple(int(value) for value in row[3] or ()),
        tag_ids=tuple(int(value) for value in row[4] or ()),
        modified_at=row[5],
        fetched_at=row[6],
        raw_html=str(row[7]),
    )


def gold_scaffold(article: ArticleSnapshot, config: ChunkConfiguration) -> dict:
    """Chunk identity for filling gold_chunks: index and digest, never the text."""
    normalized, _blocks = article.normalized()
    chunks = chunk_text(normalized, config.chunk_size, config.chunk_overlap)
    return {
        "article_id": article.article_id,
        "config_id": config.config_id,
        "chunk_count": len(chunks),
        "chunks": [
            {
                "article_id": article.article_id,
                "chunk_index": chunk.index,
                "chunk_sha256": chunk.content_hash,
            }
            for chunk in chunks
        ],
    }


async def measure_configuration_run(
    article: ArticleSnapshot,
    config: ChunkConfiguration,
    embedder: EmbeddingClient,
    repository: Repository,
    request_id: str,
) -> dict:
    started = perf_counter()
    normalized, logical_blocks = article.normalized()
    chunks = chunk_text(normalized, config.chunk_size, config.chunk_overlap)
    check_chunk_count(len(chunks), article.article_id, request_id)

    # PoC Plan section 9 Phase 2 step 5 measures the article from just before the
    # first embedding request to the end of the index insertion. The timer starts
    # here, after chunking, and is wall clock: everything between the embedding
    # calls counts, so the total is never below what the article really took.
    article_started = perf_counter()
    vectors: list[list[float]] = []
    embedding_total_ms = 0.0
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
        embedding_total_ms += response.latency_ms
        model_id = response.model_id
        model_revision = response.model_revision
        dimensions = response.dimensions

    write_started = perf_counter()
    try:
        repository.replace_article(
            article.article_id,
            article.source_url,
            article.title,
            article.category_ids,
            article.tag_ids,
            article.modified_at,
            article.fetched_at,
            article.raw_html,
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
    write_finished = perf_counter()
    repository_write_ms = (write_finished - write_started) * 1000
    # The step 5 quantity: wall clock from the first embedding request to the end
    # of the write. embedding_total_ms and repository_write_ms are the breakdown
    # of this interval, not its definition.
    total_ms = (write_finished - article_started) * 1000
    elapsed_ms = (perf_counter() - started) * 1000

    baseline = chunk_text(normalized, config.chunk_size, 0)
    character_total = sum(len(chunk.content) for chunk in chunks)
    duplicated = character_total - sum(len(chunk.content) for chunk in baseline)
    return {
        "config_id": config.config_id,
        "chunk_size": config.chunk_size,
        "chunk_overlap": config.chunk_overlap,
        "chunk_count": len(chunks),
        "embedding_count": len(vectors),
        "character_total": character_total,
        "overlap_duplicated_characters": max(duplicated, 0),
        "embedding_total_ms": round(embedding_total_ms, 3),
        "repository_write_ms": round(repository_write_ms, 3),
        "total_ms": round(total_ms, 3),
        "elapsed_ms": round(elapsed_ms, 3),
        "within_article_budget": within_article_budget(total_ms),
        "model_id": model_id,
        "model_revision": model_revision,
        "dimensions": dimensions,
    }


async def run_phase2(
    article: ArticleSnapshot,
    configurations: list[ChunkConfiguration],
    embedder: EmbeddingClient,
    repository: Repository,
    context: Phase2Context,
) -> dict:
    if not configurations:
        raise IngestStageError(
            STAGE_CONFIGURATION, ValueError("no DOPEN-01 candidate configuration was derived")
        )
    measured = []
    for config in configurations:
        request_id = f"{context.run_id}:{article.article_id}:{config.config_id}"
        trace_event(
            request_id,
            "phase2_configuration_started",
            article_id=article.article_id,
            config_id=config.config_id,
        )
        measured.append(
            await measure_configuration_run(
                article, config, embedder, repository, request_id
            )
        )
        trace_event(
            request_id,
            "phase2_configuration_completed",
            article_id=article.article_id,
            config_id=config.config_id,
        )
    return {
        "run_id": context.run_id,
        "target_git_commit": context.target_git_commit,
        # Phase 2 compares configurations, so no single runtime config applies.
        "config_id": "phase2-dopen01-comparison",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": context.execution_command,
        "exit_code": 0,
        "vm_state": context.vm_state,
        "status": "ok",
        "article_id": article.article_id,
        "configuration_count": len(measured),
        "configurations": measured,
        # The database is left holding the last configuration that was written.
        "final_configuration": measured[-1]["config_id"],
        "article_budget_ms": ARTICLE_BUDGET_MS,
    }


async def run(
    evidence_path: Path | None,
    context: Phase2Context,
    article_id: int | None,
    scaffold_path: Path | None = None,
) -> dict:
    try:
        settings = get_settings()
    except Exception as exc:
        raise IngestStageError(STAGE_CONFIGURATION, exc) from exc
    try:
        article = load_article_snapshot(settings.database_dsn, article_id)
    except Exception as exc:
        raise IngestStageError(STAGE_REPOSITORY, exc) from exc

    configurations = build_configurations(article.raw_html)
    embedder = build_embedding_client(settings)
    repository = Repository(settings.database_dsn)
    # The runtime chunk configuration, read from the settings rather than pinned
    # here, so the index ends on whatever the rest of the PoC is running under.
    baseline = configuration(settings.chunk_size, settings.chunk_overlap)

    try:
        evidence = await run_phase2(article, configurations, embedder, repository, context)
    except Exception as exc:
        stage, cause = resolve_failure(exc)
        # A candidate may already have been written, so put the baseline back
        # before reporting. The original failure is what gets reported.
        restore_status = RESTORE_NOT_REQUIRED
        if configurations:
            restore_status = await _restore_runtime_baseline(
                article, baseline, embedder, repository, context
            )
        raise Phase2StageError(stage, cause, restore_status) from exc

    # run_phase2 writes each candidate in turn and leaves the last one in the
    # index. A measurement may not redefine what the runtime index holds, so the
    # baseline is written back before the run can report success.
    try:
        measurement = await measure_configuration_run(
            article, baseline, embedder, repository, f"{context.run_id}:restore"
        )
    except Exception as exc:
        stage, cause = resolve_failure(exc)
        raise Phase2StageError(stage, cause, RESTORE_FAILED) from exc
    evidence = {**evidence, **end_state(baseline, measurement, RESTORE_COMPLETED)}

    if scaffold_path and configurations:
        scaffold_path.parent.mkdir(parents=True, exist_ok=True)
        scaffold_path.write_text(
            json.dumps(
                [gold_scaffold(article, config) for config in configurations],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    if evidence_path:
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return evidence


async def _restore_runtime_baseline(
    article: ArticleSnapshot,
    baseline: ChunkConfiguration,
    embedder: EmbeddingClient,
    repository: Repository,
    context: Phase2Context,
) -> str:
    """Best effort: never raises, so it cannot replace the original failure."""
    trace_event(context.run_id, "phase2_restore_started", article_id=article.article_id)
    try:
        await measure_configuration_run(
            article, baseline, embedder, repository, f"{context.run_id}:restore"
        )
    except Exception:
        trace_event(context.run_id, "phase2_restore_failed", article_id=article.article_id)
        return RESTORE_FAILED
    trace_event(context.run_id, "phase2_restore_completed", article_id=article.article_id)
    return RESTORE_COMPLETED


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--vm-state", type=Path, required=True)
    parser.add_argument("--article-id", type=int, default=None)
    parser.add_argument("--gold-scaffold", type=Path, default=None)
    args = parser.parse_args()
    context = Phase2Context(
        run_id=args.run_id or str(uuid.uuid4()),
        target_git_commit=args.target_git_commit,
        execution_command=shlex.join(sys.argv),
        vm_state=json.loads(args.vm_state.read_text(encoding="utf-8")),
    )
    try:
        result = asyncio.run(
            run(args.evidence, context, args.article_id, args.gold_scaffold)
        )
    except Exception as exc:
        failure = {
            "run_id": context.run_id,
            "target_git_commit": context.target_git_commit,
            "config_id": "phase2-dopen01-comparison",
            "captured_at": None,
            "execution_command": context.execution_command,
            "exit_code": 1,
            "vm_state": context.vm_state,
            "status": "error",
            **failure_report(exc),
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
