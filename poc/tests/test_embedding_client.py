"""Tests for the Ollama-backed embedding client.

Embedding now runs on the kuro-pc Ollama instance over the private LAN instead
of a SentenceTransformers service inside the arbw-poc VM. The client speaks
Ollama's native /api/embed, resolves the model digest from /api/tags, and keeps
the Qwen query prompt that the previous provider applied server-side.
"""
import httpx
import pytest
import respx

from arbw_poc.embedding_client import EmbeddingClient
from arbw_poc.generation import (
    FIXED_DIMENSIONS,
    FIXED_MODEL_ID,
    QUERY_PROMPT,
    GenerationConditionMismatch,
)


BASE_URL = "http://10.0.0.20:11434"
EMBED_URL = f"{BASE_URL}/api/embed"
TAGS_URL = f"{BASE_URL}/api/tags"
DIGEST = "b" * 64
OTHER_DIGEST = "c" * 64


def tags_response(digest: str = DIGEST, name: str = FIXED_MODEL_ID) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "models": [
                {"name": "some-other:latest", "digest": "a" * 64},
                {"name": name, "digest": digest},
            ]
        },
    )


def embed_response(count: int = 1, dimensions: int = FIXED_DIMENSIONS) -> httpx.Response:
    response_vectors = [[0.0] * dimensions for _ in range(count)]
    return httpx.Response(
        200, json={"model": FIXED_MODEL_ID, "embeddings": response_vectors}
    )


def client(expected_digest: str = DIGEST, timeout: float = 30.0) -> EmbeddingClient:
    return EmbeddingClient(BASE_URL, timeout, expected_digest=expected_digest)


@respx.mock
async def test_embed_uses_the_ollama_native_endpoint() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    route = respx.post(EMBED_URL).mock(return_value=embed_response())

    result = await client().embed(["passage text"], "document", "req-1")

    assert len(route.calls) == 1
    sent = route.calls.last.request
    import json

    body = json.loads(sent.content)
    assert body["model"] == FIXED_MODEL_ID
    assert body["input"] == ["passage text"]
    # Truncation would silently change the generation condition.
    assert body["truncate"] is False
    assert result.model_id == FIXED_MODEL_ID
    assert result.dimensions == FIXED_DIMENSIONS
    assert len(result.vectors) == 1


@respx.mock
async def test_query_input_carries_the_qwen_query_prompt() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    route = respx.post(EMBED_URL).mock(return_value=embed_response())

    await client().embed(["障害時の確認方法"], "query", "req-1")

    import json

    body = json.loads(route.calls.last.request.content)
    assert body["input"] == [QUERY_PROMPT + "障害時の確認方法"]
    assert QUERY_PROMPT.endswith("Query:")


@respx.mock
async def test_document_input_is_not_prompted() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    route = respx.post(EMBED_URL).mock(return_value=embed_response(count=2))

    await client().embed(["chunk one", "chunk two"], "document", "req-1")

    import json

    body = json.loads(route.calls.last.request.content)
    assert body["input"] == ["chunk one", "chunk two"]
    assert all(not text.startswith("Instruct:") for text in body["input"])


@respx.mock
async def test_model_revision_is_the_resolved_ollama_digest() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    respx.post(EMBED_URL).mock(return_value=embed_response())

    result = await client().embed(["text"], "document", "req-1")

    assert result.model_revision == DIGEST
    assert len(result.model_revision) == 64


@respx.mock
async def test_digest_prefixed_with_sha256_is_normalised() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response(digest=f"sha256:{DIGEST}"))
    respx.post(EMBED_URL).mock(return_value=embed_response())

    result = await client().embed(["text"], "document", "req-1")
    assert result.model_revision == DIGEST


@respx.mock
async def test_a_different_digest_fails_the_generation_condition() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response(digest=OTHER_DIGEST))
    respx.post(EMBED_URL).mock(return_value=embed_response())

    with pytest.raises(GenerationConditionMismatch):
        await client().embed(["text"], "document", "req-1")


@respx.mock
async def test_a_missing_model_fails_preflight() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response(name="different:model"))

    with pytest.raises(GenerationConditionMismatch):
        await client().preflight()


@respx.mock
async def test_preflight_is_resolved_once_and_reused() -> None:
    tags = respx.get(TAGS_URL).mock(return_value=tags_response())
    respx.post(EMBED_URL).mock(return_value=embed_response())

    embedder = client()
    await embedder.embed(["a"], "document", "req-1")
    await embedder.embed(["b"], "document", "req-2")

    assert len(tags.calls) == 1


@respx.mock
async def test_unexpected_dimensions_are_rejected() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    respx.post(EMBED_URL).mock(return_value=embed_response(dimensions=768))

    with pytest.raises(GenerationConditionMismatch):
        await client().embed(["text"], "document", "req-1")


@respx.mock
async def test_a_short_vector_count_is_rejected() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    respx.post(EMBED_URL).mock(return_value=embed_response(count=1))

    with pytest.raises(ValueError):
        await client().embed(["a", "b"], "document", "req-1")


@respx.mock
async def test_embedding_client_makes_exactly_one_attempt_per_embed() -> None:
    """Embedding is still not retried; the remote model is the slow part."""
    respx.get(TAGS_URL).mock(return_value=tags_response())
    route = respx.post(EMBED_URL).mock(side_effect=httpx.ReadTimeout("read timed out"))

    with pytest.raises(httpx.ReadTimeout):
        await client().embed(["text"], "document", "req-1")
    assert len(route.calls) == 1


@respx.mock
async def test_embedding_client_does_not_retry_a_connect_timeout() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    route = respx.post(EMBED_URL).mock(side_effect=httpx.ConnectTimeout("connect timed out"))

    with pytest.raises(httpx.ConnectTimeout):
        await client().embed(["text"], "document", "req-1")
    assert len(route.calls) == 1


@respx.mock
async def test_preflight_reports_the_resolved_identity() -> None:
    respx.get(TAGS_URL).mock(return_value=tags_response())
    identity = await client().preflight()
    assert identity.model_id == FIXED_MODEL_ID
    assert identity.model_revision == DIGEST
    assert identity.dimensions == FIXED_DIMENSIONS


def test_client_requires_an_expected_digest() -> None:
    with pytest.raises(ValueError):
        EmbeddingClient(BASE_URL, 30.0, expected_digest="")
    with pytest.raises(ValueError):
        EmbeddingClient(BASE_URL, 30.0, expected_digest="a" * 40)
