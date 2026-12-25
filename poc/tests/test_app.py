from datetime import datetime, timezone

from fastapi import HTTPException
import pytest

import arbw_poc.app as app_module
from arbw_poc.config import Settings
from arbw_poc.embedding_client import EmbeddingResponse
from arbw_poc.repository import SearchHit


FIXED_REVISION = "9999999999999999999999999999999999999999999999999999999999999999"


def settings(limit: int = 5) -> Settings:
    return Settings(database_dsn="postgresql://example", search_limit=limit)


@pytest.mark.asyncio
async def test_search_contract_caps_results_and_propagates_request_id(monkeypatch) -> None:
    calls: dict[str, object] = {}
    events = []

    class FakeEmbedder:
        def __init__(self, *_args):
            pass

        async def embed(self, texts, input_type, request_id):
            calls["embedding"] = (texts, input_type, request_id)
            return EmbeddingResponse(
                vectors=[[0.0] * 1024],
                model_id="qwen3-embedding:0.6b",
                model_revision=FIXED_REVISION,
                dimensions=1024,
                latency_ms=1.0,
                request_id=request_id,
            )

    class FakeRepository:
        def __init__(self, _dsn):
            pass

        def search(self, *args):
            calls["repository"] = args
            return [
                SearchHit(
                    article_id=1,
                    source_url="https://example.invalid/1",
                    title="title",
                    modified_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
                    chunk_index=0,
                )
            ]

    monkeypatch.setattr(app_module, "get_settings", lambda: settings(5))
    monkeypatch.setattr(app_module, "build_embedding_client", lambda _s: FakeEmbedder())
    monkeypatch.setattr(app_module, "Repository", FakeRepository)
    monkeypatch.setattr(app_module.uuid, "uuid4", lambda: "request-1")
    monkeypatch.setattr(
        app_module, "trace_event", lambda request_id, stage, **details: events.append((request_id, stage))
    )

    response = await app_module.search(app_module.SearchRequest(query="query", limit=20))
    payload = response.model_dump()
    assert response.request_id == "request-1"
    assert response.requested_limit == 20
    assert response.applied_limit == 5
    assert calls["embedding"][2] == "request-1"
    assert calls["repository"][1] == 5
    assert calls["repository"][5] == "request-1"
    assert "distance" not in payload["results"][0]
    assert payload["results"][0]["modified_at"] == datetime(2026, 9, 1, tzinfo=timezone.utc)
    assert {request_id for request_id, _stage in events} == {"request-1"}


@pytest.mark.asyncio
async def test_embedding_failure_does_not_search_and_has_no_retry(monkeypatch) -> None:
    calls = 0

    class FailingEmbedder:
        def __init__(self, *_args):
            pass

        async def embed(self, *_args):
            nonlocal calls
            calls += 1
            raise RuntimeError("unavailable")

    class ForbiddenRepository:
        def __init__(self, _dsn):
            raise AssertionError("repository must not be constructed")

    monkeypatch.setattr(app_module, "get_settings", lambda: settings())
    monkeypatch.setattr(app_module, "build_embedding_client", lambda _s: FailingEmbedder())
    monkeypatch.setattr(app_module, "Repository", ForbiddenRepository)
    monkeypatch.setattr(app_module, "trace_event", lambda *_args, **_kwargs: None)
    with pytest.raises(HTTPException) as exc_info:
        await app_module.search(app_module.SearchRequest(query="query", limit=20))
    assert exc_info.value.status_code == 503
    assert calls == 1


@pytest.mark.asyncio
async def test_model_condition_mismatch_does_not_search(monkeypatch) -> None:
    class MismatchedEmbedder:
        def __init__(self, *_args):
            pass

        async def embed(self, _texts, _input_type, request_id):
            return EmbeddingResponse(
                vectors=[[0.0] * 1024],
                model_id="different/model",
                model_revision=FIXED_REVISION,
                dimensions=1024,
                latency_ms=1.0,
                request_id=request_id,
            )

    class ForbiddenRepository:
        def __init__(self, _dsn):
            raise AssertionError("repository must not be constructed")

    monkeypatch.setattr(app_module, "get_settings", lambda: settings())
    monkeypatch.setattr(app_module, "build_embedding_client", lambda _s: MismatchedEmbedder())
    monkeypatch.setattr(app_module, "Repository", ForbiddenRepository)
    monkeypatch.setattr(app_module, "trace_event", lambda *_args, **_kwargs: None)
    with pytest.raises(HTTPException):
        await app_module.search(app_module.SearchRequest(query="query", limit=20))
