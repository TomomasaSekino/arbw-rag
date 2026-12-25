from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from arbw_poc import query_gold_scaffold
from arbw_poc.wordpress import WordPressArticle


COMMIT = "a" * 40
VM_STATE = {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}
BODY_MARKER = "CONFIDENTIAL ARTICLE BODY"


def article(article_id: int, url: str, title: str) -> WordPressArticle:
    timestamp = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return WordPressArticle(
        article_id=article_id,
        url=url,
        title_html=title,
        content_html=f"<h2>{title}</h2><p>{BODY_MARKER} {'x' * 1400}</p>",
        category_ids=(1,),
        tag_ids=(2,),
        modified_at=timestamp,
        fetched_at=timestamp,
    )


def test_canonical_url_decodes_percent_escapes_and_removes_query_fragment() -> None:
    assert query_gold_scaffold.canonical_url(
        "HTTPS://SITE-A.EXAMPLE/%E3%83%86%E3%82%B9%E3%83%88?x=1#frag"
    ) == "https://site-a.example/テスト/"


def test_safe_record_contains_only_public_identity_and_first_chunk_hash() -> None:
    record = query_gold_scaffold.safe_record(
        article(123, "https://example.test/post/", "Example"),
        query_gold_scaffold.configuration(640, 64),
    )
    assert set(record) == {"article_id", "source_url", "chunk_count", "gold_chunk"}
    assert record["article_id"] == 123
    assert record["gold_chunk"]["article_id"] == 123
    assert record["gold_chunk"]["chunk_index"] == 0
    assert len(record["gold_chunk"]["chunk_sha256"]) == 64
    serialized = json.dumps(record, ensure_ascii=False)
    assert BODY_MARKER not in serialized
    assert "Example" not in serialized
    for forbidden in (
        "content_html",
        "raw_html",
        "normalized",
        "logical_blocks",
        "vector",
    ):
        assert forbidden not in serialized


@pytest.mark.asyncio
async def test_collect_uses_runtime_chunk_configuration_and_selected_order(monkeypatch) -> None:
    class Settings:
        wordpress_base_url = "https://example.test"
        wordpress_username = None
        wordpress_app_password = None
        wordpress_timeout_seconds = 60.0
        chunk_size = 640
        chunk_overlap = 64

    available = [
        article(2, "https://example.test/two/", "Two"),
        article(1, "https://example.test/one/", "One"),
    ]

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def fetch_published(self, limit: int):
            assert limit == 100
            return available

    monkeypatch.setattr(query_gold_scaffold, "get_settings", lambda: Settings())
    monkeypatch.setattr(query_gold_scaffold, "WordPressClient", FakeClient)
    result = await query_gold_scaffold.collect(
        ["https://example.test/one/", "https://example.test/two/"],
        run_id="scaffold-1",
        target_git_commit=COMMIT,
        execution_command="python -m arbw_poc.query_gold_scaffold",
        vm_state=dict(VM_STATE),
    )
    assert result["baseline_configuration"] == "chunk640-overlap64"
    assert [row["article_id"] for row in result["articles"]] == [1, 2]
    assert result["article_count"] == 2
    serialized = json.dumps(result, ensure_ascii=False)
    assert BODY_MARKER not in serialized
    assert "One" not in serialized
    assert "Two" not in serialized


@pytest.mark.asyncio
async def test_collect_reports_only_the_missing_count(monkeypatch) -> None:
    class Settings:
        wordpress_base_url = "https://example.test"
        wordpress_username = None
        wordpress_app_password = None
        wordpress_timeout_seconds = 60.0
        chunk_size = 640
        chunk_overlap = 64

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def fetch_published(self, _limit: int):
            return []

    monkeypatch.setattr(query_gold_scaffold, "get_settings", lambda: Settings())
    monkeypatch.setattr(query_gold_scaffold, "WordPressClient", FakeClient)
    with pytest.raises(ValueError) as excinfo:
        await query_gold_scaffold.collect(
            ["https://example.test/private-looking-path/"],
            run_id="scaffold-1",
            target_git_commit=COMMIT,
            execution_command="collector",
            vm_state=dict(VM_STATE),
        )
    assert str(excinfo.value) == "selected published article was not found: 1"
    assert "private-looking-path" not in str(excinfo.value)


def test_selected_tuning_sources_are_six_unique_public_urls() -> None:
    path = Path(__file__).resolve().parents[1] / "query-gold" / "selected_urls.txt"
    urls = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(urls) == 6
    assert len(set(urls)) == 6
    assert all(url.startswith("https://site-a.example/") for url in urls)
