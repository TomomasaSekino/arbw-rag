#!/usr/bin/env python3
"""Verify and summarize safe Query/Gold scaffold evidence."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

from arbw_poc.sensitive_scan import scan_paths


SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CONFIG_PATTERN = re.compile(r"^chunk[0-9]+-overlap[0-9]+$")
URL_PATTERN = re.compile(r"^https://site-a\.example/[^@\s]*$")
EXPECTED_ARTICLES = 6
TOP_LEVEL_FIELDS = {
    "run_id",
    "target_git_commit",
    "config_id",
    "captured_at",
    "execution_command",
    "exit_code",
    "vm_state",
    "status",
    "baseline_configuration",
    "article_count",
    "articles",
}
ARTICLE_FIELDS = {"article_id", "source_url", "chunk_count", "gold_chunk"}
GOLD_CHUNK_FIELDS = {"article_id", "chunk_index", "chunk_sha256"}


def require_exact_fields(value: dict, expected: set[str], label: str) -> None:
    if set(value) != expected:
        raise ValueError(f"{label} fields do not match the safe scaffold contract")


def validate(payload: dict, expected_commit: str) -> dict:
    require_exact_fields(payload, TOP_LEVEL_FIELDS, "top-level")
    if not SHA_PATTERN.fullmatch(expected_commit):
        raise ValueError("expected commit must be a full lowercase SHA")
    if payload["target_git_commit"] != expected_commit:
        raise ValueError("target commit mismatch")
    if payload["config_id"] != "query-gold-scaffold":
        raise ValueError("unexpected scaffold config_id")
    if payload["status"] != "ok" or payload["exit_code"] != 0:
        raise ValueError("scaffold run did not complete successfully")
    datetime.fromisoformat(payload["captured_at"])
    if not isinstance(payload["run_id"], str) or not payload["run_id"]:
        raise ValueError("run_id is required")
    if not isinstance(payload["execution_command"], str) or not payload["execution_command"]:
        raise ValueError("execution_command is required")
    if not CONFIG_PATTERN.fullmatch(str(payload["baseline_configuration"])):
        raise ValueError("invalid baseline configuration")
    state = payload["vm_state"]
    if not isinstance(state, dict) or set(state) != {"aixiac", "arbw-poc", "poc"}:
        raise ValueError("VM state is incomplete")
    if state != {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}:
        raise ValueError("VM non-interference contract is not satisfied")
    articles = payload["articles"]
    if not isinstance(articles, list) or len(articles) != EXPECTED_ARTICLES:
        raise ValueError("exactly six source articles are required")
    if payload["article_count"] != len(articles):
        raise ValueError("article_count mismatch")
    ids: list[int] = []
    urls: list[str] = []
    for index, article in enumerate(articles):
        label = f"articles[{index}]"
        if not isinstance(article, dict):
            raise ValueError(f"{label} must be an object")
        require_exact_fields(article, ARTICLE_FIELDS, label)
        article_id = article["article_id"]
        if not isinstance(article_id, int) or isinstance(article_id, bool):
            raise ValueError(f"{label}.article_id must be an integer")
        if not URL_PATTERN.fullmatch(str(article["source_url"])):
            raise ValueError(f"{label}.source_url is not an approved public article URL")
        if not isinstance(article["chunk_count"], int) or article["chunk_count"] < 1:
            raise ValueError(f"{label}.chunk_count must be positive")
        gold = article["gold_chunk"]
        if not isinstance(gold, dict):
            raise ValueError(f"{label}.gold_chunk must be an object")
        require_exact_fields(gold, GOLD_CHUNK_FIELDS, f"{label}.gold_chunk")
        if gold["article_id"] != article_id or gold["chunk_index"] != 0:
            raise ValueError(f"{label}.gold_chunk must identify baseline chunk zero")
        if not SHA256_PATTERN.fullmatch(str(gold["chunk_sha256"])):
            raise ValueError(f"{label}.gold_chunk SHA-256 is invalid")
        ids.append(article_id)
        urls.append(article["source_url"])
    if len(ids) != len(set(ids)) or len(urls) != len(set(urls)):
        raise ValueError("source article ids and URLs must be unique")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    try:
        payload = validate(
            json.loads(args.path.read_text(encoding="utf-8")), args.expected_commit
        )
        findings = scan_paths(args.path)
        if findings:
            labels = ",".join(sorted({label for _path, label in findings}))
            raise ValueError(f"sensitive scaffold evidence detected: {labels}")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Query/Gold scaffold verification failed: {exc}", file=sys.stderr)
        return 1

    print("QUERY_GOLD_SCAFFOLD=verified")
    print(f"baseline_configuration={payload['baseline_configuration']}")
    print(f"article_count={payload['article_count']}")
    for index, article in enumerate(payload["articles"]):
        gold = article["gold_chunk"]
        print(f"articles[{index}].article_id={article['article_id']}")
        print(f"articles[{index}].source_url={article['source_url']}")
        print(f"articles[{index}].chunk_count={article['chunk_count']}")
        print(f"articles[{index}].gold_chunk_index={gold['chunk_index']}")
        print(f"articles[{index}].gold_chunk_sha256={gold['chunk_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
