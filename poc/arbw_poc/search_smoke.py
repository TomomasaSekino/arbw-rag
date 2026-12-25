"""Phase 1 search-path smoke against the article production ingest already stored.

Confirms one path end to end:

    Query text -> query Embedding -> pgvector search -> top hit -> source metadata

The query is derived from the stored article itself, so no query text is kept in
the repository. The smoke reads one row to find the target article and otherwise
only calls the ARBW search API; it never writes to the database.

The failure-stage vocabulary from arbw_poc.ingest is reused as is and extended
here with the search stage, so arbw_poc.ingest stays untouched.
"""
import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shlex
import sys
from time import perf_counter
import uuid

import httpx
import psycopg

from .config import Settings, get_settings
from .ingest import (
    FAILURE_STAGES as INGEST_FAILURE_STAGES,
    STAGE_CONFIGURATION,
    STAGE_REPOSITORY,
    IngestStageError,
    resolve_failure,
)
from .trace import trace_event


SEARCH_URL = "http://127.0.0.1:18080/search"
SEARCH_TIMEOUT_SECONDS = 30.0
QUERY_SOURCE = "article_title"

STAGE_SEARCH = "search"
FAILURE_STAGES = INGEST_FAILURE_STAGES | {STAGE_SEARCH}

SOURCE_METADATA_FIELDS = ("article_id", "source_url", "title", "modified_at", "chunk_index")


@dataclass(frozen=True)
class TargetArticle:
    article_id: int
    title: str


@dataclass(frozen=True)
class SearchSmokeContext:
    run_id: str
    target_git_commit: str
    config_id: str
    execution_command: str
    vm_state: dict[str, str]


def load_target_article(dsn: str, article_id: int | None = None) -> TargetArticle:
    """Read the target article's identity. Falls back to the newest ingested row."""
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor:
        if article_id is None:
            cursor.execute(
                "SELECT article_id, title FROM articles ORDER BY fetched_at DESC LIMIT 1"
            )
        else:
            cursor.execute(
                "SELECT article_id, title FROM articles WHERE article_id = %s", (article_id,)
            )
        row = cursor.fetchone()
    if row is None:
        raise ValueError("no ingested article is available for the search smoke")
    return TargetArticle(article_id=int(row[0]), title=str(row[1]))


async def run_search_smoke(
    target: TargetArticle, settings: Settings, context: SearchSmokeContext
) -> dict:
    started = perf_counter()
    query = target.title.strip()
    if not query:
        raise IngestStageError(
            STAGE_SEARCH, ValueError("the target article has no usable query text")
        )
    trace_event(context.run_id, "search_smoke_started", article_id=target.article_id)
    try:
        async with httpx.AsyncClient(timeout=SEARCH_TIMEOUT_SECONDS) as client:
            response = await client.post(
                SEARCH_URL, json={"query": query, "limit": settings.search_limit}
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:
        raise IngestStageError(STAGE_SEARCH, exc) from exc

    results = payload["results"]
    if not results:
        raise IngestStageError(STAGE_SEARCH, ValueError("search returned no result"))
    top = results[0]
    # Checked before any field is dereferenced so a missing key fails as a
    # search-stage result defect rather than an unknown-stage KeyError.
    missing = [
        field for field in SOURCE_METADATA_FIELDS if top.get(field) in (None, "")
    ]
    if missing:
        raise IngestStageError(
            STAGE_SEARCH,
            ValueError(f"search result is missing source metadata: {', '.join(missing)}"),
        )
    if top["article_id"] != target.article_id:
        raise IngestStageError(
            STAGE_SEARCH, ValueError("the target article was not the top search hit")
        )
    if any("distance" in item for item in results):
        raise IngestStageError(
            STAGE_SEARCH, ValueError("search response exposed internal distance")
        )
    if payload["applied_limit"] != settings.search_limit:
        raise IngestStageError(
            STAGE_SEARCH, ValueError("ARBW result limit was not applied")
        )
    trace_event(context.run_id, "search_smoke_completed", article_id=target.article_id)

    return {
        "run_id": context.run_id,
        "target_git_commit": context.target_git_commit,
        "config_id": context.config_id,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": context.execution_command,
        "exit_code": 0,
        "vm_state": context.vm_state,
        "status": "ok",
        "article_id": target.article_id,
        "query_source": QUERY_SOURCE,
        "query_sha256": sha256(query.encode("utf-8")).hexdigest(),
        "result_count": len(results),
        "requested_limit": payload["requested_limit"],
        "applied_limit": payload["applied_limit"],
        "top_article_id": top["article_id"],
        "top_chunk_index": top["chunk_index"],
        "source_metadata_present": True,
        "distance_absent": True,
        "request_id_present": bool(payload["request_id"]),
        "embed_ms": payload["embed_ms"],
        "vector_ms": payload["vector_ms"],
        "total_ms": payload["total_ms"],
    }


async def run(
    evidence_path: Path | None, context: SearchSmokeContext, article_id: int | None
) -> dict:
    try:
        settings = get_settings()
    except Exception as exc:
        raise IngestStageError(STAGE_CONFIGURATION, exc) from exc
    try:
        target = load_target_article(settings.database_dsn, article_id)
    except Exception as exc:
        raise IngestStageError(STAGE_REPOSITORY, exc) from exc

    evidence = await run_search_smoke(target, settings, context)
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
    parser.add_argument("--article-id", type=int, default=None)
    args = parser.parse_args()
    context = SearchSmokeContext(
        run_id=args.run_id or str(uuid.uuid4()),
        target_git_commit=args.target_git_commit,
        config_id=args.config_id,
        execution_command=shlex.join(sys.argv),
        vm_state=json.loads(args.vm_state.read_text(encoding="utf-8")),
    )
    try:
        result = asyncio.run(run(args.evidence, context, args.article_id))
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
