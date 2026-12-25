from datetime import datetime, timezone

import pytest

from arbw_poc.chunk_tuning import configuration
from arbw_poc.embedding_client import EmbeddingResponse
from arbw_poc.generation import FIXED_DIMENSIONS, FIXED_MODEL_ID
from arbw_poc.phase2_runner import ArticleSnapshot
from arbw_poc.repository import SearchHit


MODEL_REVISION = "9" * 64


def hit(article_id: int, chunk_index: int) -> SearchHit:
    return SearchHit(
        article_id=article_id,
        source_url=f"https://example.invalid/{article_id}/",
        title=f"article-{article_id}",
        modified_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        chunk_index=chunk_index,
    )


def snapshot(article_id: int) -> ArticleSnapshot:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return ArticleSnapshot(
        article_id=article_id,
        source_url=f"https://example.invalid/{article_id}/",
        title=f"article-{article_id}",
        category_ids=(),
        tag_ids=(),
        modified_at=now,
        fetched_at=now,
        raw_html="<h2>heading</h2><p>body</p>",
    )


def approved_dataset() -> dict:
    from arbw_poc.dataset import compute_dataset_sha256

    queries = []
    kinds = ["direct_term", "direct_term", "paraphrase", "paraphrase", "multi_concept", "multi_concept"]
    for index, kind in enumerate(kinds, start=1):
        article_id = 1000 + index
        queries.append(
            {
                "id": f"Q{index}",
                "type": kind,
                "query": f"query {index}",
                "gold_article_ids": [article_id],
                "gold_chunks": [
                    {
                        "article_id": article_id,
                        "chunk_index": index,
                        "chunk_sha256": f"{index:064x}",
                    }
                ],
                "rationale": "grounded",
                "incorrect_boundary": "other article",
                "author": "Codex",
            }
        )
    dataset = {
        "dataset_kind": "tuning",
        "dataset_version": "tuning-v1",
        "dataset_sha256": "",
        "queries": queries,
        "approvals": {},
    }
    digest = compute_dataset_sha256(dataset)
    dataset["dataset_sha256"] = digest
    dataset["approvals"] = {
        "independent_review": {
            "approved": True,
            "reviewer": "ChatGPT",
            "dataset_version": "tuning-v1",
            "dataset_sha256": digest,
        },
        "human_approval": {
            "approved": True,
            "approver": "Human",
            "dataset_version": "tuning-v1",
            "dataset_sha256": digest,
        },
    }
    return dataset


def test_quality_candidates_are_the_four_performance_measured_configurations() -> None:
    from arbw_poc.phase2_quality import QUALITY_CONFIGURATIONS

    assert QUALITY_CONFIGURATIONS == (
        configuration(300, 0),
        configuration(300, 50),
        configuration(700, 0),
        configuration(700, 100),
    )


def test_phase2_quality_uses_article_gold_not_configuration_dependent_chunk_gold() -> None:
    from arbw_poc.phase2_quality import score_query

    item = approved_dataset()["queries"][0]
    record = score_query(item, [hit(1001, 99), hit(9999, 0)])

    assert record == {
        "id": "Q1",
        "top1_hit": True,
        "top5_hit": True,
        "top1_article_id": 1001,
        "top5_article_ids": [1001, 9999],
    }


def test_phase2_quality_record_never_contains_query_text_chunk_text_or_vectors() -> None:
    from arbw_poc.phase2_quality import score_query

    item = approved_dataset()["queries"][0]
    record = score_query(item, [hit(9999, 4)])
    serialized = repr(record).lower()

    assert record["id"] == "Q1"
    assert record["top5_hit"] is False
    assert "query 1" not in serialized
    assert "chunk_sha256" not in serialized
    assert "vector" not in serialized


def test_quality_dataset_must_be_fully_approved_tuning_data() -> None:
    from arbw_poc.phase2_quality import load_quality_queries

    dataset = approved_dataset()
    assert len(load_quality_queries(dataset)) == 6

    dataset["approvals"]["human_approval"]["approved"] = False
    with pytest.raises(ValueError, match="human_approval approval is required"):
        load_quality_queries(dataset)


def test_selected_article_ids_come_only_from_gold_articles() -> None:
    from arbw_poc.phase2_quality import selected_article_ids

    dataset = approved_dataset()
    assert selected_article_ids(dataset["queries"]) == (1001, 1002, 1003, 1004, 1005, 1006)


@pytest.mark.asyncio
async def test_configuration_search_is_limited_to_the_fixed_tuning_article_set(monkeypatch) -> None:
    import arbw_poc.phase2_quality as quality

    async def fake_measure(*_args, **_kwargs):
        return {}

    class FakeEmbedder:
        async def embed(self, _texts, _input_type, request_id):
            return EmbeddingResponse(
                vectors=[[0.0] * FIXED_DIMENSIONS],
                model_id=FIXED_MODEL_ID,
                model_revision=MODEL_REVISION,
                dimensions=FIXED_DIMENSIONS,
                latency_ms=1.0,
                request_id=request_id,
            )

    class FakeRepository:
        def __init__(self):
            self.corpora = []

        def search_subset(
            self, _vector, _limit, _model_id, _revision, _dimensions, article_ids, _request_id
        ):
            self.corpora.append(article_ids)
            return [hit(article_ids[0], 7)]

    monkeypatch.setattr(quality, "measure_configuration_run", fake_measure)
    articles = [snapshot(1001), snapshot(1002), snapshot(1003), snapshot(1004), snapshot(1005), snapshot(1006)]
    repository = FakeRepository()
    result = await quality.evaluate_configuration(
        configuration(300, 0),
        articles,
        approved_dataset()["queries"],
        FakeEmbedder(),
        repository,
        "run-1",
    )

    assert result["query_count"] == 6
    assert repository.corpora == [(1001, 1002, 1003, 1004, 1005, 1006)] * 6


@pytest.mark.asyncio
async def test_restore_rewrites_preexisting_articles_and_deletes_tuning_only_articles(monkeypatch) -> None:
    import arbw_poc.phase2_quality as quality

    rewritten = []

    async def fake_measure(article, config, *_args, **_kwargs):
        rewritten.append((article.article_id, config.config_id))
        return {}

    class FakeRepository:
        def __init__(self):
            self.deleted = []

        def delete_article(self, article_id, _request_id):
            self.deleted.append(article_id)

    monkeypatch.setattr(quality, "measure_configuration_run", fake_measure)
    repository = FakeRepository()
    await quality.restore_runtime_state(
        {1001: snapshot(1001)},
        (1001, 1002),
        configuration(800, 0),
        object(),
        repository,
        "run-1",
    )

    assert rewritten == [(1001, "chunk800-overlap0")]
    assert repository.deleted == [1002]
