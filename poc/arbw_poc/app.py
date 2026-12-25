from datetime import datetime
from time import perf_counter
import uuid

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .config import get_settings
from .embedding_client import EmbeddingClient, build_embedding_client
from .generation import GenerationConditionMismatch, validate_generation_condition
from .repository import Repository
from .trace import trace_event


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2_000)
    limit: int = Field(default=20, ge=1, le=100)


class SearchResult(BaseModel):
    article_id: int
    source_url: str
    title: str
    modified_at: datetime
    chunk_index: int


class SearchResponse(BaseModel):
    request_id: str
    requested_limit: int
    applied_limit: int
    results: list[SearchResult]
    embed_ms: float
    vector_ms: float
    format_ms: float
    total_ms: float


app = FastAPI(title="ARBW minimal PoC")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/search", response_model=SearchResponse)
async def search(request: SearchRequest) -> SearchResponse:
    started = perf_counter()
    request_id = str(uuid.uuid4())
    trace_event(request_id, "request_received")
    settings = get_settings()
    embedder = build_embedding_client(settings)
    try:
        trace_event(request_id, "embedding_started")
        embedding = await embedder.embed([request.query], "query", request_id)
    except Exception as exc:
        trace_event(request_id, "embedding_failed", error_type=type(exc).__name__)
        raise HTTPException(status_code=503, detail="IERR-07: embedding service unavailable") from exc
    try:
        validate_generation_condition(
            embedding.model_id, embedding.model_revision, embedding.dimensions
        )
    except GenerationConditionMismatch as exc:
        trace_event(request_id, "embedding_condition_mismatch")
        raise HTTPException(
            status_code=503, detail="IERR-07: embedding generation condition mismatch"
        ) from exc
    trace_event(request_id, "embedding_completed")
    applied_limit = min(request.limit, settings.search_limit)
    vector_started = perf_counter()
    trace_event(request_id, "vector_search_started", applied_limit=applied_limit)
    hits = Repository(settings.database_dsn).search(
        embedding.vectors[0],
        applied_limit,
        embedding.model_id,
        embedding.model_revision,
        embedding.dimensions,
        request_id,
    )
    vector_ms = (perf_counter() - vector_started) * 1000
    trace_event(request_id, "vector_search_completed", result_count=len(hits))

    format_started = perf_counter()
    results = [SearchResult(**hit.__dict__) for hit in hits]
    format_ms = (perf_counter() - format_started) * 1000
    total_ms = (perf_counter() - started) * 1000
    trace_event(
        request_id,
        "response_completed",
        format_ms=round(format_ms, 3),
        total_ms=round(total_ms, 3),
    )
    return SearchResponse(
        request_id=request_id,
        requested_limit=request.limit,
        applied_limit=applied_limit,
        results=results,
        embed_ms=round(embedding.latency_ms, 3),
        vector_ms=round(vector_ms, 3),
        format_ms=round(format_ms, 3),
        total_ms=round(total_ms, 3),
    )
