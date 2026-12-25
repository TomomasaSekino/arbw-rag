"""The fixed embedding generation condition.

Embeddings are produced by the Ollama instance on kuro-pc, so a model is
identified by its Ollama name and its full 64-character manifest digest. The
previous provider was SentenceTransformers, whose identity was a 40-character
Hugging Face commit SHA; a revision of that length can no longer identify the
model and is rejected.
"""
from dataclasses import dataclass
import re


FIXED_MODEL_ID = "qwen3-embedding:0.6b"
FIXED_DIMENSIONS = 1024

# Ollama manifest digests are SHA-256, so 64 lowercase hex characters.
DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Kept byte for byte from the SentenceTransformers "query" prompt this PoC used,
# so query vectors stay comparable with the stored document vectors. Ollama has
# no server-side prompt, so the client applies it. Documents are never prompted.
QUERY_PROMPT = (
    "Instruct: Given a web search query, retrieve relevant passages "
    "that answer the query\nQuery:"
)


class GenerationConditionMismatch(ValueError):
    pass


@dataclass(frozen=True)
class GenerationCondition:
    model_id: str
    model_revision: str
    dimensions: int


def normalize_digest(digest: str) -> str:
    """Ollama reports digests bare or prefixed with the algorithm."""
    return digest[len("sha256:") :] if digest.startswith("sha256:") else digest


def validate_generation_condition(model_id: str, model_revision: str, dimensions: int) -> None:
    if model_id != FIXED_MODEL_ID:
        raise GenerationConditionMismatch(
            "embedding model does not match the fixed PoC condition"
        )
    if dimensions != FIXED_DIMENSIONS:
        raise GenerationConditionMismatch(
            "embedding dimensions do not match the fixed PoC condition"
        )
    if not isinstance(model_revision, str) or not DIGEST_PATTERN.fullmatch(model_revision):
        raise GenerationConditionMismatch(
            "embedding model revision must be a full lowercase Ollama digest"
        )


def validate_model_digest(actual: str, expected: str) -> None:
    """The resolved digest must be exactly the one the PoC pinned."""
    if normalize_digest(actual) != normalize_digest(expected):
        raise GenerationConditionMismatch(
            "the Ollama model digest does not match the pinned PoC digest"
        )
