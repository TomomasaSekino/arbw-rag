import pytest

from arbw_poc.chunk_tuning import configuration
from arbw_poc.phase2_runner import ArticleSnapshot


def snapshot(article_id: int) -> ArticleSnapshot:
    from datetime import datetime, timezone

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return ArticleSnapshot(
        article_id=article_id,
        source_url=f"https://example.invalid/{article_id}/",
        title="title",
        category_ids=(),
        tag_ids=(),
        modified_at=now,
        fetched_at=now,
        raw_html="<h2>heading</h2><p>body</p>",
    )


def test_gold_binding_must_match_the_current_baseline_chunk_identity(monkeypatch) -> None:
    import arbw_poc.phase2_quality as quality

    monkeypatch.setattr(
        quality,
        "gold_scaffold",
        lambda article, _config: {
            "article_id": article.article_id,
            "chunks": [{"article_id": article.article_id, "chunk_index": 1, "chunk_sha256": "a" * 64}],
        },
    )
    queries = [{"gold_chunks": [{"article_id": 1019, "chunk_index": 1, "chunk_sha256": "a" * 64}]}]
    quality.validate_gold_bindings([snapshot(1019)], queries, configuration(800, 0))

    queries[0]["gold_chunks"][0]["chunk_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="approved Gold no longer matches"):
        quality.validate_gold_bindings([snapshot(1019)], queries, configuration(800, 0))
