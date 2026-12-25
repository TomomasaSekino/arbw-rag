from datetime import datetime, timezone
import json
import sys

import pytest

from arbw_poc.config import Settings
from arbw_poc.embedding_client import EmbeddingResponse
from arbw_poc.generation import GenerationConditionMismatch
from arbw_poc.ingest import ingest_article
from arbw_poc.wordpress import WordPressArticle


FIXED_REVISION = "9999999999999999999999999999999999999999999999999999999999999999"


def article() -> WordPressArticle:
    timestamp = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return WordPressArticle(
        article_id=10,
        url="https://example.invalid/10",
        title_html="Title",
        content_html="<h2>Heading</h2><p>Body</p>",
        category_ids=(2, 3),
        tag_ids=(7,),
        modified_at=timestamp,
        fetched_at=timestamp,
    )


def settings() -> Settings:
    return Settings(database_dsn="postgresql://example", embedding_model_digest="9999999999999999999999999999999999999999999999999999999999999999")


@pytest.mark.asyncio
async def test_ingest_separates_content_and_writes_non_sensitive_manifest() -> None:
    captured = {}

    class Embedder:
        async def embed(self, texts, input_type, request_id):
            captured["embedding"] = (texts, input_type, request_id)
            return EmbeddingResponse(
                vectors=[[0.0] * 1024],
                model_id="qwen3-embedding:0.6b",
                model_revision=FIXED_REVISION,
                dimensions=1024,
                latency_ms=1.0,
                request_id=request_id,
            )

    class Repository:
        def replace_article(self, *args):
            captured["repository"] = args

    record = await ingest_article(article(), Embedder(), Repository(), settings(), "run:10")
    repository_args = captured["repository"]
    assert repository_args[3] == (2, 3)
    assert repository_args[4] == (7,)
    assert repository_args[7] == "<h2>Heading</h2><p>Body</p>"
    assert repository_args[8] == "Heading\n\nBody"
    assert repository_args[9] == ["Heading", "Body"]
    assert record["categories"] == [2, 3]
    assert record["tags"] == [7]
    assert len(record["body_sha256"]) == 64
    assert "content_html" not in record
    assert "normalized_content" not in record


@pytest.mark.asyncio
async def test_ingest_model_mismatch_does_not_write_repository() -> None:
    class Embedder:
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
        def replace_article(self, *_args):
            raise AssertionError("repository must not be called")

    with pytest.raises(GenerationConditionMismatch):
        await ingest_article(article(), Embedder(), ForbiddenRepository(), settings(), "run:10")


@pytest.mark.asyncio
async def test_run_builds_the_wordpress_client_with_the_configured_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from arbw_poc import ingest as ingest_module

    captured: dict = {}

    class RecordingWordPressClient:
        def __init__(self, base_url, username=None, app_password=None, **kwargs):
            captured["base_url"] = base_url
            captured["kwargs"] = kwargs

        async def fetch_published(self, _limit):
            return []

    monkeypatch.setattr(
        ingest_module,
        "get_settings",
        lambda: Settings(
            embedding_model_digest="9999999999999999999999999999999999999999999999999999999999999999",
            database_dsn="postgresql://example",
            wordpress_base_url="https://wp.example",
            wordpress_timeout_seconds=75,
        ),
    )
    monkeypatch.setattr(ingest_module, "WordPressClient", RecordingWordPressClient)
    monkeypatch.setattr(ingest_module, "build_embedding_client", lambda _s: None)
    monkeypatch.setattr(ingest_module, "Repository", lambda *_a: None)
    context = ingest_module.EvidenceContext(
        run_id="run-1",
        target_git_commit="a" * 40,
        config_id="config-1",
        execution_command="cmd",
        vm_state={},
    )
    await ingest_module.run(1, tmp_path / "evidence.json", context)
    assert captured["kwargs"]["timeout_seconds"] == 75.0



def test_exhausted_wordpress_timeout_records_only_a_safe_error_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Reproduces the Phase 6/8 ReadTimeout incident end to end."""
    import json

    import httpx
    import respx

    from arbw_poc import ingest as ingest_module
    from arbw_poc import wordpress as wordpress_module

    app_password = "app-pass" + "word-secret-marker"
    monkeypatch.setattr(
        ingest_module,
        "get_settings",
        lambda: Settings(
            embedding_model_digest="9999999999999999999999999999999999999999999999999999999999999999",
            database_dsn="postgresql://dsn-secret-marker@127.0.0.1/db",
            wordpress_base_url="https://wp.example",
            wordpress_username="wp-user",
            wordpress_app_password=app_password,
        ),
    )
    # Keep the real client and its real retry logic; only remove the wait.
    real_client = wordpress_module.WordPressClient
    monkeypatch.setattr(
        ingest_module,
        "WordPressClient",
        lambda *args, **kwargs: real_client(*args, **kwargs, retry_backoff_seconds=0),
    )

    evidence = tmp_path / "ingest.json"
    vm_state = tmp_path / "vm-state.json"
    vm_state.write_text(
        json.dumps({"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "/opt/arbw-poc/poc/arbw_poc/ingest.py",
            "--limit",
            "1",
            "--evidence",
            str(evidence),
            "--run-id",
            "wp-timeout-1",
            "--target-git-commit",
            "a" * 40,
            "--config-id",
            "chunk800-overlap0-limit5",
            "--vm-state",
            str(vm_state),
        ],
    )

    with respx.mock:
        route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
            side_effect=httpx.ReadTimeout("read timed out")
        )
        assert ingest_module.main() == 1

    assert len(route.calls) == wordpress_module.DEFAULT_MAX_ATTEMPTS
    payload = json.loads(evidence.read_text(encoding="utf-8"))
    assert payload["status"] == "error"
    assert payload["error_type"] == "ReadTimeout"
    assert payload["captured_at"] is None
    raw = evidence.read_text(encoding="utf-8")
    for secret in (app_password, "wp-user", "dsn-secret-marker", "wp.example"):
        assert secret not in raw


OLLAMA_BASE_URL = "http://127.0.0.1:11434"
EMBED_URL = f"{OLLAMA_BASE_URL}/api/embed"
TAGS_URL = f"{OLLAMA_BASE_URL}/api/tags"
WORDPRESS_POSTS_URL = "https://wp.example/wp-json/wp/v2/posts"
WORDPRESS_POST = {
    "id": 512,
    "link": "https://wp.example/post/512",
    "title": {"rendered": "Sample Title"},
    "content": {"rendered": "<h2>Heading</h2><p>Body marker</p>"},
    "categories": [2],
    "tags": [7],
    "modified_gmt": "2026-09-01T00:00:00",
}


def ollama_tags(_request):
    import httpx

    return httpx.Response(
        200,
        json={"models": [{"name": "qwen3-embedding:0.6b", "digest": FIXED_REVISION}]},
    )


def embedding_success(request):
    import json as _json

    import httpx

    count = len(_json.loads(request.content)["input"])
    response_vectors = [[0.0] * 1024 for _ in range(count)]
    return httpx.Response(
        200,
        json={"model": "qwen3-embedding:0.6b", "embeddings": response_vectors},
    )


def run_ingest_main(monkeypatch, tmp_path, wordpress_effect, embedding_effect) -> dict:
    """Drive the real arbw_poc.ingest CLI with both HTTP boundaries mocked."""
    import json

    import httpx
    import respx

    from arbw_poc import ingest as ingest_module
    from arbw_poc import wordpress as wordpress_module

    monkeypatch.setattr(
        ingest_module,
        "get_settings",
        lambda: Settings(
            embedding_model_digest="9999999999999999999999999999999999999999999999999999999999999999",
            database_dsn="postgresql://dsn-secret-marker@127.0.0.1/db",
            wordpress_base_url="https://wp.example",
            wordpress_username="wp-user",
            wordpress_app_password="app-pass" + "word-secret-marker",
        ),
    )
    real_client = wordpress_module.WordPressClient
    monkeypatch.setattr(
        ingest_module,
        "WordPressClient",
        lambda *args, **kwargs: real_client(*args, **kwargs, retry_backoff_seconds=0),
    )

    class FakeRepository:
        def __init__(self, *_args: object) -> None:
            pass

        def replace_article(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(ingest_module, "Repository", FakeRepository)

    tmp_path.mkdir(parents=True, exist_ok=True)
    evidence = tmp_path / "ingest.json"
    vm_state = tmp_path / "vm-state.json"
    vm_state.write_text(
        json.dumps({"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "/opt/arbw-poc/poc/arbw_poc/ingest.py",
            "--limit", "1",
            "--evidence", str(evidence),
            "--run-id", "wp-stage-1",
            "--target-git-commit", "a" * 40,
            "--config-id", "chunk800-overlap0-limit5",
            "--vm-state", str(vm_state),
        ],
    )
    with respx.mock:
        respx.get(WORDPRESS_POSTS_URL).mock(**wordpress_effect)
        respx.get(TAGS_URL).mock(side_effect=ollama_tags)
        respx.post(EMBED_URL).mock(**embedding_effect)
        exit_code = ingest_module.main()
    return {"exit_code": exit_code, "payload": json.loads(evidence.read_text(encoding="utf-8"))}


def test_failure_evidence_distinguishes_wordpress_fetch_from_embedding(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import httpx

    wordpress_ok = {
        "return_value": httpx.Response(
            200, headers={"X-WP-TotalPages": "1"}, json=[WORDPRESS_POST]
        )
    }
    timeout = {"side_effect": httpx.ReadTimeout("read timed out")}

    from_wordpress = run_ingest_main(
        monkeypatch, tmp_path / "wp", timeout, {"side_effect": embedding_success}
    )
    from_embedding = run_ingest_main(
        monkeypatch, tmp_path / "emb", wordpress_ok, timeout
    )

    # Both failures share the same exception type ...
    assert from_wordpress["payload"]["error_type"] == "ReadTimeout"
    assert from_embedding["payload"]["error_type"] == "ReadTimeout"
    # ... so the evidence must say which stage actually failed.
    assert from_wordpress["payload"]["failure_stage"] == "wordpress_fetch"
    assert from_embedding["payload"]["failure_stage"] == "embedding"


def test_embedding_read_timeout_after_a_successful_fetch_is_fully_attributed(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Reproduces run 34017871815: WordPress succeeds, the Embedding POST times out."""
    import httpx

    result = run_ingest_main(
        monkeypatch,
        tmp_path,
        {"return_value": httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[WORDPRESS_POST])},
        {"side_effect": httpx.ReadTimeout("read timed out")},
    )
    payload = result["payload"]
    assert result["exit_code"] == 1
    assert payload["exit_code"] == 1
    assert payload["status"] == "error"
    assert payload["error_type"] == "ReadTimeout"
    assert payload["failure_stage"] == "embedding"

    raw = (tmp_path / "ingest.json").read_text(encoding="utf-8")
    for leaked in (
        "Body marker",
        "wp.example",
        "https://wp.example/post/512",
        "app-pass" + "word-secret-marker",
        "wp-user",
        "dsn-secret-marker",
        "read timed out",
    ):
        assert leaked not in raw


def test_wordpress_read_timeout_is_attributed_to_the_fetch_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import httpx

    result = run_ingest_main(
        monkeypatch,
        tmp_path,
        {"side_effect": httpx.ReadTimeout("read timed out")},
        {"side_effect": embedding_success},
    )
    assert result["payload"]["failure_stage"] == "wordpress_fetch"
    assert result["payload"]["error_type"] == "ReadTimeout"


def multi_chunk_article(paragraphs: int = 7) -> WordPressArticle:
    """Long enough to produce several chunks at the default 800-character size."""
    body = "".join(f"<p>paragraph {index} {'x' * 400}</p>" for index in range(paragraphs))
    timestamp = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return WordPressArticle(
        article_id=358,
        url="https://example.invalid/358",
        title_html="Title",
        content_html=f"<h2>Heading</h2>{body}",
        category_ids=(2,),
        tag_ids=(7,),
        modified_at=timestamp,
        fetched_at=timestamp,
    )


class BatchRecordingEmbedder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def embed(self, texts, _input_type, request_id):
        self.calls.append(list(texts))
        response_vectors = [[float(len(self.calls))] * 1024 for _ in texts]
        return EmbeddingResponse(
            vectors=response_vectors,
            model_id="qwen3-embedding:0.6b",
            model_revision=FIXED_REVISION,
            dimensions=1024,
            latency_ms=5239.647,
            request_id=request_id,
        )


class CapturingRepository:
    def __init__(self) -> None:
        self.args: tuple = ()

    def replace_article(self, *args):
        self.args = args


@pytest.mark.asyncio
async def test_ingest_embeds_one_chunk_per_request() -> None:
    """Run 34060748563 measured ~5.24s for a single chunk against a 10s timeout,
    so a whole-article batch cannot fit. Each chunk gets its own request."""
    from arbw_poc.ingest import EMBEDDING_BATCH_SIZE
    from arbw_poc.text import chunk_text, extract_logical_blocks

    current = settings()
    target = multi_chunk_article()
    expected = chunk_text(
        "\n\n".join(extract_logical_blocks(target.content_html)),
        current.chunk_size,
        current.chunk_overlap,
    )
    assert len(expected) > 1, "fixture must produce several chunks"

    embedder = BatchRecordingEmbedder()
    repository = CapturingRepository()
    record = await ingest_article(target, embedder, repository, current, "run:358")

    assert EMBEDDING_BATCH_SIZE == 1
    assert len(embedder.calls) == len(expected)
    assert all(len(call) == EMBEDDING_BATCH_SIZE for call in embedder.calls)
    assert [call[0] for call in embedder.calls] == [chunk.content for chunk in expected]
    assert record["chunk_count"] == len(expected)


@pytest.mark.asyncio
async def test_ingest_preserves_vector_order_and_totals_the_latency() -> None:
    current = settings()
    target = multi_chunk_article()
    embedder = BatchRecordingEmbedder()
    repository = CapturingRepository()
    record = await ingest_article(target, embedder, repository, current, "run:358")

    chunks_passed = repository.args[10]
    vectors_passed = repository.args[11]
    assert len(vectors_passed) == len(chunks_passed)
    # Each response is tagged with its call number, so order is observable.
    assert [vector[0] for vector in vectors_passed] == [
        float(index + 1) for index in range(len(chunks_passed))
    ]
    assert repository.args[12] == "qwen3-embedding:0.6b"
    assert repository.args[13] == FIXED_REVISION
    assert repository.args[14] == 1024
    assert record["embedding_latency_ms"] == round(5239.647 * len(chunks_passed), 3)


@pytest.mark.asyncio
async def test_ingest_still_rejects_a_model_mismatch_on_a_later_chunk() -> None:
    class DriftingEmbedder:
        def __init__(self) -> None:
            self.calls = 0

        async def embed(self, texts, _input_type, request_id):
            self.calls += 1
            response_vectors = [[0.0] * 1024 for _ in texts]
            return EmbeddingResponse(
                vectors=response_vectors,
                model_id="qwen3-embedding:0.6b" if self.calls == 1 else "different/model",
                model_revision=FIXED_REVISION,
                dimensions=1024,
                latency_ms=1.0,
                request_id=request_id,
            )

    class ForbiddenRepository:
        def replace_article(self, *_args):
            raise AssertionError("repository must not be called")

    with pytest.raises(GenerationConditionMismatch):
        await ingest_article(
            multi_chunk_article(), DriftingEmbedder(), ForbiddenRepository(), settings(), "run:358"
        )


def single_paragraph_article(characters: int) -> WordPressArticle:
    timestamp = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return WordPressArticle(
        article_id=358,
        url="https://example.invalid/358",
        title_html="Title",
        content_html=f"<p>{'x' * characters}</p>",
        category_ids=(),
        tag_ids=(),
        modified_at=timestamp,
        fetched_at=timestamp,
    )


@pytest.mark.asyncio
async def test_chunk_count_above_the_threshold_warns_and_keeps_going(caplog) -> None:
    from arbw_poc.ingest import CHUNK_COUNT_WARNING_THRESHOLD

    assert CHUNK_COUNT_WARNING_THRESHOLD == 100
    target = single_paragraph_article(800 * 101)
    embedder = BatchRecordingEmbedder()
    repository = CapturingRepository()

    with caplog.at_level("WARNING"):
        record = await ingest_article(target, embedder, repository, settings(), "run:358")

    assert record["chunk_count"] == 101
    # Processing continues: every chunk is embedded and the repository is written.
    assert len(embedder.calls) == 101
    assert repository.args, "repository must still be written"

    warnings = [item for item in caplog.records if item.levelname == "WARNING"]
    assert len(warnings) == 1
    payload = json.loads(warnings[0].getMessage())
    assert payload["chunk_count"] == 101
    assert payload["warning_threshold"] == 100
    assert payload["article_id"] == 358
    assert payload["request_id"] == "run:358"


@pytest.mark.asyncio
async def test_chunk_count_at_the_threshold_does_not_warn(caplog) -> None:
    target = single_paragraph_article(800 * 100)
    repository = CapturingRepository()
    with caplog.at_level("WARNING"):
        record = await ingest_article(
            target, BatchRecordingEmbedder(), repository, settings(), "run:358"
        )
    assert record["chunk_count"] == 100
    assert [item for item in caplog.records if item.levelname == "WARNING"] == []
    assert repository.args


@pytest.mark.asyncio
async def test_zero_chunks_still_stops_with_an_error() -> None:
    empty = single_paragraph_article(0)

    class ForbiddenRepository:
        def replace_article(self, *_args):
            raise AssertionError("repository must not be called")

    with pytest.raises(ValueError, match="no searchable chunks"):
        await ingest_article(
            empty, BatchRecordingEmbedder(), ForbiddenRepository(), settings(), "run:358"
        )


@pytest.mark.asyncio
async def test_chunk_count_warning_never_carries_article_text(caplog) -> None:
    from arbw_poc.ingest import CHUNK_COUNT_WARNING_THRESHOLD

    marker = "confidential body marker"
    timestamp = datetime(2026, 9, 1, tzinfo=timezone.utc)
    target = WordPressArticle(
        article_id=358,
        url="https://example.invalid/358",
        title_html="Title",
        content_html=f"<p>{marker} {'x' * (800 * 101)}</p>",
        category_ids=(),
        tag_ids=(),
        modified_at=timestamp,
        fetched_at=timestamp,
    )
    with caplog.at_level("WARNING"):
        await ingest_article(
            target, BatchRecordingEmbedder(), CapturingRepository(), settings(), "run:358"
        )
    warnings = [item for item in caplog.records if item.levelname == "WARNING"]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert marker not in message
    assert set(json.loads(message)) == {
        "request_id",
        "stage",
        "severity",
        "article_id",
        "chunk_count",
        "warning_threshold",
    }


def test_chunk_count_threshold_is_adjustable_without_touching_ingest_article() -> None:
    from arbw_poc.ingest import check_chunk_count

    assert check_chunk_count(11, 358, "run:358", threshold=10) is True
    assert check_chunk_count(10, 358, "run:358", threshold=10) is False
