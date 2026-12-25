"""Tests for the fixed Ollama generation condition."""
import pytest

from arbw_poc.generation import (
    DIGEST_PATTERN,
    FIXED_DIMENSIONS,
    FIXED_MODEL_ID,
    QUERY_PROMPT,
    GenerationConditionMismatch,
    validate_generation_condition,
)


DIGEST = "d" * 64


def test_identity_is_the_ollama_model() -> None:
    assert FIXED_MODEL_ID == "qwen3-embedding:0.6b"
    assert FIXED_DIMENSIONS == 1024


def test_query_prompt_matches_the_previous_provider() -> None:
    assert QUERY_PROMPT == (
        "Instruct: Given a web search query, retrieve relevant passages "
        "that answer the query\nQuery:"
    )


def test_a_full_ollama_digest_is_accepted() -> None:
    assert DIGEST_PATTERN.fullmatch(DIGEST)
    validate_generation_condition(FIXED_MODEL_ID, DIGEST, FIXED_DIMENSIONS)


def test_a_forty_character_revision_is_no_longer_valid() -> None:
    """The SentenceTransformers commit SHA cannot identify an Ollama model."""
    with pytest.raises(GenerationConditionMismatch):
        validate_generation_condition(FIXED_MODEL_ID, "a" * 40, FIXED_DIMENSIONS)


@pytest.mark.parametrize(
    ("model_id", "revision", "dimensions"),
    [
        ("Qwen/Qwen3-Embedding-0.6B", DIGEST, FIXED_DIMENSIONS),
        ("different:model", DIGEST, FIXED_DIMENSIONS),
        (FIXED_MODEL_ID, "not-a-digest", FIXED_DIMENSIONS),
        (FIXED_MODEL_ID, DIGEST.upper(), FIXED_DIMENSIONS),
        (FIXED_MODEL_ID, DIGEST, 768),
    ],
)
def test_a_condition_outside_the_fixed_one_is_rejected(
    model_id: str, revision: str, dimensions: int
) -> None:
    with pytest.raises(GenerationConditionMismatch):
        validate_generation_condition(model_id, revision, dimensions)
