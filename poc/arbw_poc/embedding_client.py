"""Client for the Ollama embedding endpoint on kuro-pc.

Speaks Ollama's native API: /api/tags resolves the model's manifest digest once,
and /api/embed produces the vectors. Ollama has no server-side prompt, so the
Qwen query prompt is applied here for query input and never for document input.

Ollama returns L2-normalised vectors, so no normalisation is done here.

The client does not retry. The endpoint is a remote model on a machine ARBW does
not control: a timeout means the model is still computing, and re-posting would
queue a second inference beside the first.
"""
from dataclasses import dataclass
from time import perf_counter

import httpx

from .generation import (
    DIGEST_PATTERN,
    FIXED_DIMENSIONS,
    FIXED_MODEL_ID,
    QUERY_PROMPT,
    GenerationConditionMismatch,
    normalize_digest,
    validate_generation_condition,
    validate_model_digest,
)


EMBED_PATH = "/api/embed"
TAGS_PATH = "/api/tags"
QUERY_INPUT_TYPE = "query"


@dataclass(frozen=True)
class EmbeddingResponse:
    vectors: list[list[float]]
    model_id: str
    model_revision: str
    dimensions: int
    latency_ms: float
    request_id: str


@dataclass(frozen=True)
class ModelIdentity:
    model_id: str
    model_revision: str
    dimensions: int


class EmbeddingClient:
    def __init__(
        self,
        base_url: str,
        timeout_seconds: float,
        model_id: str = FIXED_MODEL_ID,
        expected_digest: str = "",
    ) -> None:
        digest = normalize_digest(expected_digest or "")
        if not DIGEST_PATTERN.fullmatch(digest):
            raise ValueError(
                "the pinned Ollama model digest must be 64 lowercase hex characters"
            )
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._model_id = model_id
        self._expected_digest = digest
        self._identity: ModelIdentity | None = None

    def _prepare(self, texts: list[str], input_type: str) -> list[str]:
        if input_type == QUERY_INPUT_TYPE:
            return [f"{QUERY_PROMPT}{text}" for text in texts]
        return list(texts)

    async def preflight(self) -> ModelIdentity:
        """Resolve and pin the model digest. Performed once per client."""
        if self._identity is not None:
            return self._identity
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.get(f"{self._base_url}{TAGS_PATH}")
            response.raise_for_status()
            payload = response.json()
        digest = next(
            (
                normalize_digest(str(model.get("digest", "")))
                for model in payload.get("models", [])
                if model.get("name") == self._model_id
            ),
            None,
        )
        if digest is None:
            raise GenerationConditionMismatch(
                "the pinned embedding model is not present on the Ollama host"
            )
        validate_model_digest(digest, self._expected_digest)
        validate_generation_condition(self._model_id, digest, FIXED_DIMENSIONS)
        self._identity = ModelIdentity(
            model_id=self._model_id,
            model_revision=digest,
            dimensions=FIXED_DIMENSIONS,
        )
        return self._identity

    async def embed(self, texts: list[str], input_type: str, request_id: str) -> EmbeddingResponse:
        identity = await self.preflight()
        started = perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                f"{self._base_url}{EMBED_PATH}",
                json={
                    "model": self._model_id,
                    "input": self._prepare(texts, input_type),
                    # Truncation would silently change the generation condition.
                    "truncate": False,
                },
                headers={"X-Request-ID": request_id},
            )
            response.raise_for_status()
            payload = response.json()
        latency_ms = (perf_counter() - started) * 1000

        vectors = payload.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise ValueError("embedding response returned an unexpected vector count")
        for vector in vectors:
            if not isinstance(vector, list) or len(vector) != identity.dimensions:
                raise GenerationConditionMismatch(
                    "embedding dimensions do not match the fixed PoC condition"
                )
        return EmbeddingResponse(
            vectors=vectors,
            model_id=identity.model_id,
            model_revision=identity.model_revision,
            dimensions=identity.dimensions,
            latency_ms=latency_ms,
            request_id=request_id,
        )


def build_embedding_client(settings) -> EmbeddingClient:
    """Construct the client from Settings, pinning the configured digest."""
    return EmbeddingClient(
        str(settings.embedding_url),
        settings.embedding_timeout_seconds,
        model_id=settings.model_id,
        expected_digest=settings.embedding_model_digest,
    )
