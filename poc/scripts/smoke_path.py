import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import sys
import uuid

import httpx
import psycopg

from arbw_poc.config import get_settings
from arbw_poc.embedding_client import build_embedding_client
from arbw_poc.repository import Repository
from arbw_poc.text import chunk_text


ARTICLE_ID = -9_000_001


async def run() -> dict:
    settings = get_settings()
    request_id = str(uuid.uuid4())
    fetched_at = datetime.now(timezone.utc)
    text = "運用手順の検証用データです。\n\n障害時は担当者が記録を確認します。"
    logical_blocks = text.split("\n\n")
    chunks = chunk_text(text, settings.chunk_size, settings.chunk_overlap)
    embedding = await build_embedding_client(settings).embed(
        [chunk.content for chunk in chunks], "document", request_id
    )
    repository = Repository(settings.database_dsn)
    repository.replace_article(
        ARTICLE_ID,
        "https://example.invalid/arbw-smoke",
        "ARBW smoke fixture",
        (),
        (),
        fetched_at,
        fetched_at,
        text,
        text,
        logical_blocks,
        chunks,
        embedding.vectors,
        embedding.model_id,
        embedding.model_revision,
        embedding.dimensions,
        request_id,
    )
    try:
        smoke_query = "障害時の確認方法"
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                "http://127.0.0.1:18080/search",
                json={"query": smoke_query, "limit": 20},
            )
            response.raise_for_status()
            result = response.json()
        if not result["results"] or result["results"][0]["article_id"] != ARTICLE_ID:
            raise RuntimeError("synthetic article was not returned")
        if result["applied_limit"] != settings.search_limit:
            raise RuntimeError("ARBW result limit was not applied")
        if "distance" in result["results"][0]:
            raise RuntimeError("search response exposed internal distance")
        return {
            "status": "ok",
            "scope": "synthetic Query -> local Embedding HTTP -> pgvector -> ARBW HTTP",
            "wordpress_rest": "client unit test only; actual endpoint not configured",
            "model_id": embedding.model_id,
            "model_revision": embedding.model_revision,
            "dimensions": embedding.dimensions,
            "result_count": len(result["results"]),
            "requested_limit": result["requested_limit"],
            "applied_limit": result["applied_limit"],
            "request_id_present": bool(result["request_id"]),
            "modified_at_present": bool(result["results"][0]["modified_at"]),
            "distance_absent": True,
            "embed_ms": result["embed_ms"],
            "vector_ms": result["vector_ms"],
            "total_ms": result["total_ms"],
        }
    finally:
        with psycopg.connect(settings.database_dsn) as connection:
            connection.execute("DELETE FROM articles WHERE article_id = %s", (ARTICLE_ID,))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--config-id", required=True)
    parser.add_argument("--host-snapshot", type=Path, required=True)
    args = parser.parse_args()
    run_id = args.run_id or str(uuid.uuid4())
    host_snapshot = json.loads(args.host_snapshot.read_text(encoding="utf-8"))
    vm_state = host_snapshot["vm_state"]
    try:
        details = asyncio.run(run())
    except Exception as exc:
        details = {"status": "error", "error_type": type(exc).__name__}
        exit_code = 1
    else:
        exit_code = 0
    result = {
        "evidence_type": "smoke",
        "run_id": run_id,
        "target_git_commit": args.target_git_commit,
        "config_id": args.config_id,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": shlex.join(sys.argv),
        "exit_code": exit_code,
        "vm_state": vm_state,
        "asfnps_poc_comparison": host_snapshot["asfnps_poc_comparison"],
        **details,
    }
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({"status": result["status"], "run_id": run_id}))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
