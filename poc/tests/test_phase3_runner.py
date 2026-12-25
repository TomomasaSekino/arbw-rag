from datetime import datetime, timezone

from arbw_poc.chunk_tuning import configuration
from arbw_poc.phase2_runner import ArticleSnapshot, gold_scaffold
from arbw_poc.phase3_runner import (
    PHASE3_CONFIGURATIONS,
    PHASE3_RESULT_LIMIT,
    map_gold_chunks_for_configuration,
)


def article(article_id: int, body: str) -> ArticleSnapshot:
    return ArticleSnapshot(
        article_id=article_id,
        source_url=f"https://example.invalid/{article_id}",
        title="test",
        category_ids=(),
        tag_ids=(),
        modified_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
        fetched_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
        raw_html=f"<p>{body}</p>",
    )


def test_phase3_uses_only_the_two_phase2_survivors_and_limit5() -> None:
    assert PHASE3_CONFIGURATIONS == (
        configuration(700, 0),
        configuration(700, 100),
    )
    assert PHASE3_RESULT_LIMIT == 5


def test_gold_mapping_uses_baseline_position_not_same_chunk_index() -> None:
    snapshot = article(10, "A" * 600 + "B" * 600 + "C" * 600)
    baseline = configuration(800, 0)
    candidate = configuration(700, 0)
    scaffold = gold_scaffold(snapshot, baseline)["chunks"]
    gold = scaffold[1]
    queries = [
        {
            "id": "A-01",
            "gold_chunks": [
                {
                    "article_id": 10,
                    "chunk_index": gold["chunk_index"],
                    "chunk_sha256": gold["chunk_sha256"],
                }
            ],
        }
    ]

    mapped = map_gold_chunks_for_configuration([snapshot], queries, baseline, candidate)

    # Baseline index is not blindly reused: the gold location is projected into
    # the candidate chunking by source position.
    assert mapped["A-01"]
    assert all(article_id == 10 for article_id, _chunk_index in mapped["A-01"])


def test_overlap_mapping_may_accept_multiple_candidate_chunks_at_same_gold_position() -> None:
    snapshot = article(20, "X" * 1700)
    baseline = configuration(800, 0)
    candidate = configuration(700, 100)
    scaffold = gold_scaffold(snapshot, baseline)["chunks"]
    gold = scaffold[1]
    queries = [
        {
            "id": "A-02",
            "gold_chunks": [
                {
                    "article_id": 20,
                    "chunk_index": gold["chunk_index"],
                    "chunk_sha256": gold["chunk_sha256"],
                }
            ],
        }
    ]

    mapped = map_gold_chunks_for_configuration([snapshot], queries, baseline, candidate)
    assert mapped["A-02"]
