"""Tests for the diagnostic minimal-path smoke.

The minimal smoke confirms only the WordPress -> chunk -> single embedding
boundary. It never embeds a whole article and never writes to the database.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

from arbw_poc import minimal_smoke as minimal_smoke_module
from arbw_poc.config import Settings
from arbw_poc.embedding_client import EmbeddingResponse
from arbw_poc.ingest import (
    STAGE_CONFIGURATION,
    STAGE_EMBEDDING,
    STAGE_WORDPRESS_FETCH,
)
from arbw_poc.wordpress import WordPressArticle


FIXED_MODEL_ID = "qwen3-embedding:0.6b"
FIXED_REVISION = "9999999999999999999999999999999999999999999999999999999999999999"
COMMIT = "a" * 40
VM_STATE = {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}
BODY_MARKER = "confidential body marker"
APP_PASSWORD_MARKER = "app-pass" + "word-secret-marker"
DSN_MARKER = "dsn-secret-marker"

SAFE_EVIDENCE_FIELDS = {
    "run_id",
    "target_git_commit",
    "config_id",
    "captured_at",
    "execution_command",
    "exit_code",
    "vm_state",
    "status",
    "article_id",
    "chunk_count",
    "embedded_chunk_count",
    "embedding_dimensions",
    "model_id",
    "model_revision",
    "embedding_latency_ms",
    "total_latency_ms",
}


def long_article_html(paragraphs: int = 6) -> str:
    """Long enough to produce several chunks at the default 800-character size."""
    body = "".join(f"<p>{BODY_MARKER} {index} {'x' * 400}</p>" for index in range(paragraphs))
    return f"<h2>Heading</h2>{body}"


def article(html: str | None = None) -> WordPressArticle:
    timestamp = datetime(2026, 9, 6, tzinfo=timezone.utc)
    return WordPressArticle(
        article_id=512,
        url="https://wp.example/post/512",
        title_html="Sample Title",
        content_html=html if html is not None else long_article_html(),
        category_ids=(2,),
        tag_ids=(7,),
        modified_at=timestamp,
        fetched_at=timestamp,
    )


def settings() -> Settings:
    return Settings(
        embedding_model_digest="9999999999999999999999999999999999999999999999999999999999999999",
        database_dsn=f"postgresql://{DSN_MARKER}@127.0.0.1/db",
        wordpress_base_url="https://wp.example",
        wordpress_username="wp-user",
        wordpress_app_password=APP_PASSWORD_MARKER,
    )


class RecordingEmbedder:
    def __init__(self, model_id: str = FIXED_MODEL_ID, dimensions: int = 1024) -> None:
        self.calls: list[list[str]] = []
        self._model_id = model_id
        self._dimensions = dimensions

    async def embed(self, texts, _input_type, request_id):
        self.calls.append(list(texts))
        response_vectors = [[0.0] * self._dimensions for _ in texts]
        return EmbeddingResponse(
            vectors=response_vectors,
            model_id=self._model_id,
            model_revision=FIXED_REVISION,
            dimensions=self._dimensions,
            latency_ms=12.5,
            request_id=request_id,
        )


class ForbiddenRepository:
    def __init__(self, *_args: object) -> None:
        raise AssertionError("the minimal smoke must not touch the repository")


def context() -> object:
    return minimal_smoke_module.MinimalSmokeContext(
        run_id="minimal-1",
        target_git_commit=COMMIT,
        config_id="chunk800-overlap0-limit5",
        execution_command="python -m arbw_poc.minimal_smoke",
        vm_state=dict(VM_STATE),
    )


async def test_minimal_smoke_embeds_only_the_first_chunk() -> None:
    embedder = RecordingEmbedder()
    current = settings()
    chunks_expected = minimal_smoke_module.article_chunks(article(), current)
    assert len(chunks_expected) > 1, "fixture must produce several chunks"

    evidence = await minimal_smoke_module.run_minimal_smoke(
        article(), embedder, current, context()
    )

    assert len(embedder.calls) == 1
    assert len(embedder.calls[0]) == 1
    assert embedder.calls[0][0] == chunks_expected[0].content
    assert evidence["chunk_count"] == len(chunks_expected)
    assert evidence["embedded_chunk_count"] == 1


async def test_minimal_smoke_never_writes_to_the_repository(monkeypatch) -> None:
    monkeypatch.setattr(minimal_smoke_module, "Repository", ForbiddenRepository, raising=False)
    evidence = await minimal_smoke_module.run_minimal_smoke(
        article(), RecordingEmbedder(), settings(), context()
    )
    assert evidence["status"] == "ok"


async def test_minimal_smoke_evidence_carries_only_safe_metadata() -> None:
    evidence = await minimal_smoke_module.run_minimal_smoke(
        article(), RecordingEmbedder(), settings(), context()
    )
    assert set(evidence) == SAFE_EVIDENCE_FIELDS
    assert evidence["article_id"] == 512
    assert evidence["embedding_dimensions"] == 1024
    assert evidence["model_id"] == FIXED_MODEL_ID
    assert evidence["model_revision"] == FIXED_REVISION
    assert evidence["exit_code"] == 0

    serialized = json.dumps(evidence, ensure_ascii=False)
    for leaked in (BODY_MARKER, APP_PASSWORD_MARKER, DSN_MARKER, "wp-user", "wp.example"):
        assert leaked not in serialized


async def test_minimal_smoke_validates_the_generation_condition() -> None:
    embedder = RecordingEmbedder(model_id="different/model")
    with pytest.raises(Exception) as excinfo:
        await minimal_smoke_module.run_minimal_smoke(
            article(), embedder, settings(), context()
        )
    stage, cause = minimal_smoke_module.resolve_failure(excinfo.value)
    assert stage == STAGE_EMBEDDING
    assert type(cause).__name__ == "GenerationConditionMismatch"


async def test_minimal_smoke_reports_the_embedding_stage_on_timeout() -> None:
    import httpx

    class TimingOutEmbedder:
        async def embed(self, _texts, _input_type, _request_id):
            raise httpx.ReadTimeout("read timed out")

    with pytest.raises(Exception) as excinfo:
        await minimal_smoke_module.run_minimal_smoke(
            article(), TimingOutEmbedder(), settings(), context()
        )
    stage, cause = minimal_smoke_module.resolve_failure(excinfo.value)
    assert stage == STAGE_EMBEDDING
    assert type(cause).__name__ == "ReadTimeout"


async def test_minimal_smoke_rejects_an_article_without_chunks() -> None:
    with pytest.raises(Exception) as excinfo:
        await minimal_smoke_module.run_minimal_smoke(
            article("<p>   </p>"), RecordingEmbedder(), settings(), context()
        )
    stage, _cause = minimal_smoke_module.resolve_failure(excinfo.value)
    assert stage == STAGE_WORDPRESS_FETCH


def test_minimal_smoke_cli_writes_failure_evidence_with_a_stage(monkeypatch, tmp_path) -> None:
    import httpx
    import respx

    monkeypatch.setattr(minimal_smoke_module, "get_settings", settings)

    evidence = tmp_path / "minimal.json"
    vm_state = tmp_path / "vm-state.json"
    vm_state.write_text(json.dumps(VM_STATE), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "/opt/arbw-poc/poc/arbw_poc/minimal_smoke.py",
            "--evidence", str(evidence),
            "--run-id", "minimal-1",
            "--target-git-commit", COMMIT,
            "--config-id", "chunk800-overlap0-limit5",
            "--vm-state", str(vm_state),
        ],
    )
    with respx.mock:
        respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
            side_effect=httpx.ConnectTimeout("connect timed out")
        )
        assert minimal_smoke_module.main() == 1

    payload = json.loads(evidence.read_text(encoding="utf-8"))
    assert payload["status"] == "error"
    assert payload["error_type"] == "ConnectTimeout"
    assert payload["failure_stage"] == STAGE_WORDPRESS_FETCH
    raw = evidence.read_text(encoding="utf-8")
    for leaked in (APP_PASSWORD_MARKER, DSN_MARKER, "wp-user", "wp.example"):
        assert leaked not in raw


def test_minimal_smoke_reuses_the_shared_failure_stages() -> None:
    from arbw_poc import ingest as ingest_module

    assert minimal_smoke_module.resolve_failure is ingest_module.resolve_failure
    assert STAGE_CONFIGURATION in ingest_module.FAILURE_STAGES


async def test_verifier_minimal_allowlist_matches_the_real_smoke_output() -> None:
    """Pins the verifier's literal allowlist against what the smoke actually writes."""
    import importlib.util

    repository_root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "verify_wordpress_evidence",
        repository_root / "poc" / "scripts" / "verify_wordpress_evidence.py",
    )
    assert spec is not None and spec.loader is not None
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)

    evidence = await minimal_smoke_module.run_minimal_smoke(
        article(), RecordingEmbedder(), settings(), context()
    )
    assert set(evidence) == verifier.ALLOWED_MINIMAL_FIELDS
    assert set(evidence) == SAFE_EVIDENCE_FIELDS
