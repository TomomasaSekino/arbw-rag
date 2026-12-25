"""Safe scaffold for authoring the Phase 2 tuning Query/Gold set.

Published WordPress posts are read in-memory. The output contains only the
identity required to bind a public article to the runtime baseline's first
chunk: article id, public URL, chunk count, and chunk index/SHA-256. Article
HTML, normalized text, logical blocks, chunk text, credentials, model identity
and vectors are never emitted.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import sys
from urllib.parse import unquote, urlsplit, urlunsplit

from .chunk_tuning import ChunkConfiguration, configuration
from .config import get_settings
from .phase2_runner import ArticleSnapshot, gold_scaffold
from .wordpress import WordPressArticle, WordPressClient


CONFIG_ID = "query-gold-scaffold"


def canonical_url(value: str) -> str:
    parts = urlsplit(value.strip())
    path = unquote(parts.path)
    if not path.endswith("/"):
        path += "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))


def safe_record(article: WordPressArticle, config: ChunkConfiguration) -> dict:
    snapshot = ArticleSnapshot(
        article_id=article.article_id,
        source_url=article.url,
        title=article.title_html,
        category_ids=article.category_ids,
        tag_ids=article.tag_ids,
        modified_at=article.modified_at,
        fetched_at=article.fetched_at,
        raw_html=article.content_html,
    )
    scaffold = gold_scaffold(snapshot, config)
    first = scaffold["chunks"][0]
    return {
        "article_id": article.article_id,
        "source_url": article.url,
        "chunk_count": scaffold["chunk_count"],
        "gold_chunk": {
            "article_id": first["article_id"],
            "chunk_index": first["chunk_index"],
            "chunk_sha256": first["chunk_sha256"],
        },
    }


async def collect(
    selected_urls: list[str],
    *,
    run_id: str,
    target_git_commit: str,
    execution_command: str,
    vm_state: dict[str, str],
) -> dict:
    settings = get_settings()
    if settings.wordpress_base_url is None:
        raise ValueError("WordPress base URL is not configured")
    config = configuration(settings.chunk_size, settings.chunk_overlap)
    client = WordPressClient(
        str(settings.wordpress_base_url),
        settings.wordpress_username,
        settings.wordpress_app_password,
        timeout_seconds=settings.wordpress_timeout_seconds,
    )
    articles = await client.fetch_published(100)
    by_url = {canonical_url(article.url): article for article in articles}
    records: list[dict] = []
    missing = 0
    for value in selected_urls:
        article = by_url.get(canonical_url(value))
        if article is None:
            missing += 1
            continue
        records.append(safe_record(article, config))
    if missing:
        raise ValueError(f"selected published article was not found: {missing}")
    if len(records) != len(selected_urls):
        raise ValueError("selected article count mismatch")
    return {
        "run_id": run_id,
        "target_git_commit": target_git_commit,
        "config_id": CONFIG_ID,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": execution_command,
        "exit_code": 0,
        "vm_state": vm_state,
        "status": "ok",
        "baseline_configuration": config.config_id,
        "article_count": len(records),
        "articles": records,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("selected_urls", type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--vm-state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    urls = [
        line.strip()
        for line in args.selected_urls.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    vm_state = json.loads(args.vm_state.read_text(encoding="utf-8"))
    result = asyncio.run(
        collect(
            urls,
            run_id=args.run_id,
            target_git_commit=args.target_git_commit,
            execution_command=shlex.join(sys.argv),
            vm_state=vm_state,
        )
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        "QUERY_GOLD_SCAFFOLD=ok "
        f"articles={result['article_count']} "
        f"baseline={result['baseline_configuration']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
