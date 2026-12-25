"""Tests for the Phase 1 search-path smoke against real ingested data.

Confirms Query -> query Embedding -> pgvector search -> top hit -> source
metadata, using the article that production ingest already stored. It never
writes to the database and never records the query text, article body or
vectors.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys

import httpx
import pytest
import respx

from arbw_poc import search_smoke as search_smoke_module
from arbw_poc.config import Settings
from arbw_poc.ingest import STAGE_CONFIGURATION


SEARCH_URL = "http://127.0.0.1:18080/search"
COMMIT = "a" * 40
VM_STATE = {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}
TARGET_ARTICLE_ID = 358
TARGET_TITLE = "実記事タイトル marker"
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
    "query_source",
    "query_sha256",
    "result_count",
    "requested_limit",
    "applied_limit",
    "top_article_id",
    "top_chunk_index",
    "source_metadata_present",
    "distance_absent",
    "request_id_present",
    "embed_ms",
    "vector_ms",
    "total_ms",
}


def settings() -> Settings:
    return Settings(database_dsn=f"postgresql://{DSN_MARKER}@127.0.0.1/db", embedding_model_digest="9999999999999999999999999999999999999999999999999999999999999999")


def target() -> object:
    return search_smoke_module.TargetArticle(
        article_id=TARGET_ARTICLE_ID, title=TARGET_TITLE
    )


def context() -> object:
    return search_smoke_module.SearchSmokeContext(
        run_id="search-1",
        target_git_commit=COMMIT,
        config_id="chunk800-overlap0-limit5",
        execution_command="python -m arbw_poc.search_smoke",
        vm_state=dict(VM_STATE),
    )


def hit(article_id: int = TARGET_ARTICLE_ID, chunk_index: int = 0) -> dict:
    return {
        "article_id": article_id,
        "source_url": f"https://wp.example/post/{article_id}",
        "title": TARGET_TITLE,
        "modified_at": "2026-09-01T00:00:00+00:00",
        "chunk_index": chunk_index,
    }


def search_response(results: list[dict], applied_limit: int = 5) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "request_id": "11111111-2222-3333-4444-555555555555",
            "requested_limit": applied_limit,
            "applied_limit": applied_limit,
            "results": results,
            "embed_ms": 480.5,
            "vector_ms": 12.25,
            "total_ms": 495.75,
        },
    )


@respx.mock
async def test_search_smoke_top_hit_is_the_target_article() -> None:
    route = respx.post(SEARCH_URL).mock(
        return_value=search_response([hit(), hit(chunk_index=3)])
    )
    evidence = await search_smoke_module.run_search_smoke(target(), settings(), context())

    assert len(route.calls) == 1
    assert evidence["status"] == "ok"
    assert evidence["article_id"] == TARGET_ARTICLE_ID
    assert evidence["top_article_id"] == TARGET_ARTICLE_ID
    assert evidence["source_metadata_present"] is True
    assert evidence["distance_absent"] is True
    assert evidence["request_id_present"] is True


@respx.mock
async def test_search_smoke_uses_the_configured_result_limit() -> None:
    current = settings()
    route = respx.post(SEARCH_URL).mock(
        return_value=search_response([hit()], applied_limit=current.search_limit)
    )
    evidence = await search_smoke_module.run_search_smoke(target(), current, context())

    sent = json.loads(route.calls.last.request.content)
    assert sent["limit"] == current.search_limit
    assert evidence["requested_limit"] == current.search_limit
    assert evidence["applied_limit"] == current.search_limit


@respx.mock
async def test_search_smoke_queries_with_the_article_derived_text() -> None:
    route = respx.post(SEARCH_URL).mock(return_value=search_response([hit()]))
    evidence = await search_smoke_module.run_search_smoke(target(), settings(), context())

    sent = json.loads(route.calls.last.request.content)
    assert sent["query"] == TARGET_TITLE
    assert evidence["query_source"] == search_smoke_module.QUERY_SOURCE
    assert evidence["query_sha256"] == sha256(TARGET_TITLE.encode("utf-8")).hexdigest()


@respx.mock
async def test_search_smoke_evidence_carries_only_safe_metadata() -> None:
    respx.post(SEARCH_URL).mock(return_value=search_response([hit()]))
    evidence = await search_smoke_module.run_search_smoke(target(), settings(), context())

    assert set(evidence) == SAFE_EVIDENCE_FIELDS
    serialized = json.dumps(evidence, ensure_ascii=False)
    for leaked in (TARGET_TITLE, DSN_MARKER, "wp.example"):
        assert leaked not in serialized


@respx.mock
async def test_search_smoke_fails_when_the_target_is_not_the_top_hit() -> None:
    respx.post(SEARCH_URL).mock(return_value=search_response([hit(article_id=999)]))
    with pytest.raises(Exception) as excinfo:
        await search_smoke_module.run_search_smoke(target(), settings(), context())
    stage, _cause = search_smoke_module.resolve_failure(excinfo.value)
    assert stage == search_smoke_module.STAGE_SEARCH


@respx.mock
async def test_search_smoke_fails_when_no_result_is_returned() -> None:
    respx.post(SEARCH_URL).mock(return_value=search_response([]))
    with pytest.raises(Exception) as excinfo:
        await search_smoke_module.run_search_smoke(target(), settings(), context())
    stage, _cause = search_smoke_module.resolve_failure(excinfo.value)
    assert stage == search_smoke_module.STAGE_SEARCH


@respx.mock
async def test_search_smoke_rejects_a_response_exposing_distance() -> None:
    leaking = hit()
    leaking["distance"] = 0.12
    respx.post(SEARCH_URL).mock(return_value=search_response([leaking]))
    with pytest.raises(Exception) as excinfo:
        await search_smoke_module.run_search_smoke(target(), settings(), context())
    stage, _cause = search_smoke_module.resolve_failure(excinfo.value)
    assert stage == search_smoke_module.STAGE_SEARCH


@respx.mock
async def test_search_smoke_reports_the_search_stage_on_transport_failure() -> None:
    respx.post(SEARCH_URL).mock(side_effect=httpx.ReadTimeout("read timed out"))
    with pytest.raises(Exception) as excinfo:
        await search_smoke_module.run_search_smoke(target(), settings(), context())
    stage, cause = search_smoke_module.resolve_failure(excinfo.value)
    assert stage == search_smoke_module.STAGE_SEARCH
    assert type(cause).__name__ == "ReadTimeout"


def test_search_smoke_cli_writes_failure_evidence_with_a_stage(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(search_smoke_module, "get_settings", settings)

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("ARBW_DATABASE_DSN is required")

    monkeypatch.setattr(search_smoke_module, "load_target_article", unavailable)

    evidence = tmp_path / "search.json"
    vm_state = tmp_path / "vm-state.json"
    vm_state.write_text(json.dumps(VM_STATE), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "/opt/arbw-poc/poc/arbw_poc/search_smoke.py",
            "--evidence", str(evidence),
            "--run-id", "search-1",
            "--target-git-commit", COMMIT,
            "--config-id", "chunk800-overlap0-limit5",
            "--vm-state", str(vm_state),
        ],
    )
    assert search_smoke_module.main() == 1

    payload = json.loads(evidence.read_text(encoding="utf-8"))
    assert payload["status"] == "error"
    assert payload["error_type"] == "RuntimeError"
    assert payload["failure_stage"] == search_smoke_module.STAGE_REPOSITORY
    raw = evidence.read_text(encoding="utf-8")
    for leaked in (DSN_MARKER, TARGET_TITLE):
        assert leaked not in raw


def test_search_smoke_reuses_the_shared_failure_helpers() -> None:
    from arbw_poc import ingest as ingest_module

    assert search_smoke_module.resolve_failure is ingest_module.resolve_failure
    assert STAGE_CONFIGURATION in search_smoke_module.FAILURE_STAGES


def test_search_smoke_never_writes_to_the_database() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "arbw_poc" / "search_smoke.py"
    ).read_text(encoding="utf-8")
    for forbidden in ("replace_article", "INSERT", "UPDATE", "DELETE"):
        assert forbidden not in source


@respx.mock
async def test_verifier_search_allowlist_matches_the_real_smoke_output() -> None:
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

    respx.post(SEARCH_URL).mock(return_value=search_response([hit()]))
    evidence = await search_smoke_module.run_search_smoke(target(), settings(), context())
    assert set(evidence) == verifier.ALLOWED_SEARCH_FIELDS
    assert set(evidence) == SAFE_EVIDENCE_FIELDS
    assert verifier.ALLOWED_FAILURE_STAGES == search_smoke_module.FAILURE_STAGES


@respx.mock
@pytest.mark.parametrize("missing", list(search_smoke_module.SOURCE_METADATA_FIELDS))
async def test_search_smoke_fails_when_source_metadata_is_absent(missing: str) -> None:
    incomplete = hit()
    del incomplete[missing]
    respx.post(SEARCH_URL).mock(return_value=search_response([incomplete]))
    with pytest.raises(Exception) as excinfo:
        await search_smoke_module.run_search_smoke(target(), settings(), context())
    stage, _cause = search_smoke_module.resolve_failure(excinfo.value)
    assert stage == search_smoke_module.STAGE_SEARCH


@respx.mock
@pytest.mark.parametrize("blank", ["source_url", "title", "modified_at"])
async def test_search_smoke_fails_when_source_metadata_is_empty(blank: str) -> None:
    incomplete = hit()
    incomplete[blank] = ""
    respx.post(SEARCH_URL).mock(return_value=search_response([incomplete]))
    with pytest.raises(Exception) as excinfo:
        await search_smoke_module.run_search_smoke(target(), settings(), context())
    stage, _cause = search_smoke_module.resolve_failure(excinfo.value)
    assert stage == search_smoke_module.STAGE_SEARCH


@respx.mock
async def test_search_smoke_accepts_chunk_index_zero_as_present() -> None:
    """chunk_index 0 is a real value, not missing metadata."""
    respx.post(SEARCH_URL).mock(return_value=search_response([hit(chunk_index=0)]))
    evidence = await search_smoke_module.run_search_smoke(target(), settings(), context())
    assert evidence["top_chunk_index"] == 0
    assert evidence["source_metadata_present"] is True


@respx.mock
async def test_search_smoke_never_reports_incomplete_metadata_as_ok() -> None:
    incomplete = hit()
    del incomplete["source_url"]
    respx.post(SEARCH_URL).mock(return_value=search_response([incomplete]))
    with pytest.raises(Exception):
        await search_smoke_module.run_search_smoke(target(), settings(), context())
