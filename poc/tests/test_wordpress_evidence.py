import asyncio
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys

import pytest

from arbw_poc import ingest as ingest_module
from arbw_poc.config import Settings
from arbw_poc.embedding_client import EmbeddingResponse
from arbw_poc.wordpress import WordPressArticle


COMMIT = "b" * 40
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "verify_wordpress_evidence",
    REPOSITORY_ROOT / "poc" / "scripts" / "verify_wordpress_evidence.py",
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
validate_evidence = MODULE.validate_evidence
ALLOWED_FIELDS = MODULE.ALLOWED_FIELDS
ALLOWED_FAILURE_FIELDS = MODULE.ALLOWED_FAILURE_FIELDS
ALLOWED_ARTICLE_FIELDS = MODULE.ALLOWED_ARTICLE_FIELDS

FIXED_MODEL_ID = "qwen3-embedding:0.6b"
FIXED_REVISION = "9999999999999999999999999999999999999999999999999999999999999999"
RUN_ID = "wp-42-1-20260906T010203Z-999"
CONFIG_ID = "chunk800-overlap0-limit5"
VM_STATE = {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}

BODY_FIELD = "content_" + "html"
VECTOR_FIELD = "vec" + "tor"
QUERY_FIELD = "que" + "ry"
PASSWORD_FIELD = "app_" + "password"


def article() -> dict:
    return {
        "article_id": 1234,
        "url": "https://wordpress.example/hello-world",
        "title": "Published article title",
        "categories": [2, 3],
        "tags": [7],
        "modified_at": "2026-09-01T00:00:00+00:00",
        "fetched_at": "2026-09-06T00:00:00+00:00",
        "body_sha256": "d" * 64,
        "chunk_count": 3,
        "embedding_latency_ms": 42.5,
        "total_latency_ms": 91.25,
        "model_id": "qwen3-embedding:0.6b",
        "model_revision": "9999999999999999999999999999999999999999999999999999999999999999",
        "dimensions": 1024,
    }


def payload() -> dict:
    return {
        "run_id": "wp-1-1-20260906T000000Z-42",
        "target_git_commit": COMMIT,
        "config_id": "chunk800-overlap0-limit5",
        "captured_at": "2026-09-06T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.ingest --limit 1",
        "exit_code": 0,
        "vm_state": {
            "aixiac": "stopped",
            "arbw-poc": "running",
            "poc": "running_unchanged",
        },
        "status": "ok",
        "article_count": 1,
        "articles": [article()],
    }


def write(tmp_path: Path, data: dict) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "ingest.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def check(tmp_path: Path, data: dict, allow_failed_run: bool = False) -> dict:
    return validate_evidence(write(tmp_path, data), COMMIT, 1, allow_failed_run)


def evidence_context() -> object:
    return ingest_module.EvidenceContext(
        run_id=RUN_ID,
        target_git_commit=COMMIT,
        config_id=CONFIG_ID,
        execution_command="python -m arbw_poc.ingest --limit 1",
        vm_state=dict(VM_STATE),
    )


def real_success_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Evidence written by the real arbw_poc.ingest success path."""
    timestamp = datetime(2026, 9, 6, tzinfo=timezone.utc)

    class FakeWordPressClient:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def fetch_published(self, limit: int) -> list[WordPressArticle]:
            return [
                WordPressArticle(
                    article_id=512,
                    url="https://wp.example/post/512",
                    title_html="Sample Title",
                    content_html="<h2>Heading</h2><p>Body</p>",
                    category_ids=(2,),
                    tag_ids=(7,),
                    modified_at=timestamp,
                    fetched_at=timestamp,
                )
            ][:limit]

    class FakeEmbeddingClient:
        def __init__(self, *_args: object) -> None:
            pass

        async def embed(self, texts: list[str], _input_type: str, request_id: str):
            return EmbeddingResponse(
                vectors=[[0.0] * 1024 for _ in texts],
                model_id=FIXED_MODEL_ID,
                model_revision=FIXED_REVISION,
                dimensions=1024,
                latency_ms=12.5,
                request_id=request_id,
            )

    class FakeRepository:
        def __init__(self, *_args: object) -> None:
            pass

        def replace_article(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(
        ingest_module,
        "get_settings",
        lambda: Settings(
            embedding_model_digest="9999999999999999999999999999999999999999999999999999999999999999",
            database_dsn="postgresql://example",
            wordpress_base_url="https://wp.example",
        ),
    )
    monkeypatch.setattr(ingest_module, "WordPressClient", FakeWordPressClient)
    monkeypatch.setattr(ingest_module, "build_embedding_client", lambda _s: FakeEmbeddingClient())
    monkeypatch.setattr(ingest_module, "Repository", FakeRepository)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "ingest.json"
    asyncio.run(ingest_module.run(1, path, evidence_context()))
    return path


def real_failure_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Evidence written by the real arbw_poc.ingest failure path."""

    async def failing_run(*_args: object, **_kwargs: object) -> dict:
        raise RuntimeError("ARBW_WORDPRESS_BASE_URL is required")

    monkeypatch.setattr(ingest_module, "run", failing_run)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "ingest.json"
    vm_state = tmp_path / "vm-state.json"
    vm_state.write_text(json.dumps(VM_STATE), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "/opt/arbw-poc/poc/arbw_poc/ingest.py",
            "--limit",
            "1",
            "--evidence",
            str(path),
            "--run-id",
            RUN_ID,
            "--target-git-commit",
            COMMIT,
            "--config-id",
            CONFIG_ID,
            "--vm-state",
            str(vm_state),
        ],
    )
    assert ingest_module.main() == 1
    return path


def test_valid_single_article_evidence_is_accepted(tmp_path: Path) -> None:
    assert check(tmp_path, payload())["article_count"] == 1


@pytest.mark.parametrize(
    "field",
    [
        BODY_FIELD,
        VECTOR_FIELD,
        QUERY_FIELD,
        PASSWORD_FIELD,
        "logical_blocks",
        "base_url",
        "username",
    ],
)
def test_forbidden_field_at_top_level_is_rejected(tmp_path: Path, field: str) -> None:
    data = payload()
    data[field] = "leaked"
    with pytest.raises(ValueError, match="forbidden evidence field"):
        check(tmp_path, data)


@pytest.mark.parametrize("field", [BODY_FIELD, VECTOR_FIELD, "chunks"])
def test_forbidden_field_inside_article_is_rejected(tmp_path: Path, field: str) -> None:
    data = payload()
    data["articles"][0][field] = "leaked"
    with pytest.raises(ValueError, match="forbidden evidence field"):
        check(tmp_path, data)


def test_unlisted_metadata_field_is_rejected(tmp_path: Path) -> None:
    data = payload()
    data["extra_metadata"] = "unexpected"
    with pytest.raises(ValueError, match="unexpected fields"):
        check(tmp_path, data)


def test_unlisted_article_field_is_rejected(tmp_path: Path) -> None:
    data = payload()
    data["articles"][0]["excerpt"] = "unexpected"
    with pytest.raises(ValueError, match="unexpected fields"):
        check(tmp_path, data)


def test_missing_required_field_is_rejected(tmp_path: Path) -> None:
    data = payload()
    del data["config_id"]
    with pytest.raises(ValueError, match="required fields missing"):
        check(tmp_path, data)


def test_commit_mismatch_is_rejected(tmp_path: Path) -> None:
    data = payload()
    data["target_git_commit"] = "c" * 40
    with pytest.raises(ValueError, match="target_git_commit does not match"):
        check(tmp_path, data)


@pytest.mark.parametrize(
    "state",
    [
        {"aixiac": "running", "arbw-poc": "running", "poc": "running_unchanged"},
        {"aixiac": "stopped", "arbw-poc": "running", "poc": "stopped"},
        {"aixiac": "stopped", "arbw-poc": "stopped", "poc": "running_unchanged"},
    ],
)
def test_unsafe_vm_state_is_rejected(tmp_path: Path, state: dict) -> None:
    data = payload()
    data["vm_state"] = state
    with pytest.raises(ValueError):
        check(tmp_path, data)


def test_article_count_must_match_records(tmp_path: Path) -> None:
    data = payload()
    data["article_count"] = 2
    with pytest.raises(ValueError, match="article_count does not match"):
        check(tmp_path, data)


def test_more_than_one_article_is_rejected(tmp_path: Path) -> None:
    data = payload()
    data["articles"] = [article(), article()]
    data["article_count"] = 2
    with pytest.raises(ValueError, match="expected 1 article"):
        check(tmp_path, data)


def test_model_condition_mismatch_is_rejected(tmp_path: Path) -> None:
    data = payload()
    data["articles"][0]["dimensions"] = 768
    with pytest.raises(ValueError, match="fixed PoC model condition"):
        check(tmp_path, data)


def test_url_with_embedded_credentials_is_rejected(tmp_path: Path) -> None:
    data = payload()
    data["articles"][0]["url"] = "https://user:pass@wordpress.example/hello-world"
    with pytest.raises(ValueError, match="without credentials"):
        check(tmp_path, data)


def test_body_digest_must_be_sha256(tmp_path: Path) -> None:
    data = payload()
    data["articles"][0]["body_sha256"] = "short"
    with pytest.raises(ValueError, match="body_sha256"):
        check(tmp_path, data)


def test_real_ingest_failure_evidence_is_rejected_by_default_and_allowed_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = real_failure_evidence(tmp_path / "failed", monkeypatch)
    data = json.loads(path.read_text(encoding="utf-8"))
    # arbw_poc.ingest cannot timestamp a run that ingested no article.
    assert data["captured_at"] is None
    assert set(data) == ALLOWED_FAILURE_FIELDS

    with pytest.raises(ValueError, match="status error"):
        validate_evidence(path, COMMIT, 1, False)
    verified = validate_evidence(path, COMMIT, 1, True)
    assert verified["error_type"] == "RuntimeError"
    assert verified["exit_code"] == 1


def test_real_ingest_success_evidence_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = real_success_evidence(tmp_path / "ok", monkeypatch)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == ALLOWED_FIELDS
    assert set(data["articles"][0]) == ALLOWED_ARTICLE_FIELDS
    assert validate_evidence(path, COMMIT, 1, False)["article_count"] == 1


def test_hand_built_fixture_matches_the_real_ingest_field_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = json.loads(
        real_success_evidence(tmp_path / "ok", monkeypatch).read_text(encoding="utf-8")
    )
    assert set(payload()) == set(real)
    assert set(article()) == set(real["articles"][0])


def test_success_evidence_requires_a_real_timestamp(tmp_path: Path) -> None:
    data = payload()
    data["captured_at"] = None
    with pytest.raises(ValueError, match="captured_at must be an ISO 8601 timestamp"):
        check(tmp_path, data)

    data["captured_at"] = "not-a-timestamp"
    with pytest.raises(ValueError):
        check(tmp_path, data)


def test_failed_run_still_rejects_a_malformed_timestamp(tmp_path: Path) -> None:
    data = {
        "run_id": RUN_ID,
        "target_git_commit": COMMIT,
        "config_id": CONFIG_ID,
        "captured_at": "not-a-timestamp",
        "execution_command": "python -m arbw_poc.ingest --limit 1",
        "exit_code": 1,
        "vm_state": dict(VM_STATE),
        "status": "error",
        "error_type": "RuntimeError",
    }
    with pytest.raises(ValueError):
        check(tmp_path, data, allow_failed_run=True)


ALLOWED_FAILURE_STAGES = MODULE.ALLOWED_FAILURE_STAGES


def failure_payload(stage: str = "embedding") -> dict:
    return {
        "run_id": RUN_ID,
        "target_git_commit": COMMIT,
        "config_id": CONFIG_ID,
        "captured_at": None,
        "execution_command": "python -m arbw_poc.ingest --limit 1",
        "exit_code": 1,
        "vm_state": dict(VM_STATE),
        "status": "error",
        "error_type": "ReadTimeout",
        "failure_stage": stage,
    }


def test_verifier_failure_stages_match_the_ingest_definition() -> None:
    from arbw_poc import search_smoke as search_smoke_module

    assert ALLOWED_FAILURE_STAGES == search_smoke_module.FAILURE_STAGES
    assert ingest_module.FAILURE_STAGES < ALLOWED_FAILURE_STAGES


@pytest.mark.parametrize("stage", sorted(ingest_module.FAILURE_STAGES))
def test_every_defined_failure_stage_is_accepted(tmp_path: Path, stage: str) -> None:
    verified = check(tmp_path / stage, failure_payload(stage), allow_failed_run=True)
    assert verified["failure_stage"] == stage


def test_unknown_failure_stage_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unsupported failure_stage"):
        check(tmp_path, failure_payload("https://wp.example/leaked"), allow_failed_run=True)


def test_success_evidence_must_not_carry_a_failure_stage(tmp_path: Path) -> None:
    data = payload()
    data["failure_stage"] = "embedding"
    with pytest.raises(ValueError, match="unexpected fields"):
        check(tmp_path, data)


def test_failure_stage_is_required_in_failure_evidence(tmp_path: Path) -> None:
    data = failure_payload()
    del data["failure_stage"]
    with pytest.raises(ValueError, match="required fields missing"):
        check(tmp_path, data, allow_failed_run=True)


ALLOWED_MINIMAL_FIELDS = getattr(MODULE, "ALLOWED_MINIMAL_FIELDS", frozenset())


def minimal_payload() -> dict:
    return {
        "run_id": RUN_ID,
        "target_git_commit": COMMIT,
        "config_id": CONFIG_ID,
        "captured_at": "2026-09-06T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.minimal_smoke",
        "exit_code": 0,
        "vm_state": dict(VM_STATE),
        "status": "ok",
        "article_id": 512,
        "chunk_count": 7,
        "embedded_chunk_count": 1,
        "embedding_dimensions": 1024,
        "model_id": FIXED_MODEL_ID,
        "model_revision": FIXED_REVISION,
        "embedding_latency_ms": 42.5,
        "total_latency_ms": 91.25,
    }


def check_minimal(tmp_path: Path, data: dict, allow_failed_run: bool = False) -> dict:
    return validate_evidence(
        write(tmp_path, data), COMMIT, 1, allow_failed_run, kind="minimal"
    )


def test_minimal_smoke_evidence_is_accepted(tmp_path: Path) -> None:
    verified = check_minimal(tmp_path, minimal_payload())
    assert verified["chunk_count"] == 7
    assert verified["embedded_chunk_count"] == 1


def test_minimal_allowlist_matches_what_the_minimal_smoke_produces() -> None:
    assert ALLOWED_MINIMAL_FIELDS == set(minimal_payload())


def test_minimal_evidence_is_rejected_under_the_ingest_kind(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unexpected fields"):
        check(tmp_path, minimal_payload())


def test_ingest_evidence_is_rejected_under_the_minimal_kind(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unexpected fields"):
        check_minimal(tmp_path, payload())


def test_minimal_evidence_must_embed_exactly_one_chunk(tmp_path: Path) -> None:
    data = minimal_payload()
    data["embedded_chunk_count"] = 7
    with pytest.raises(ValueError, match="exactly one chunk"):
        check_minimal(tmp_path, data)


def test_minimal_evidence_rejects_a_forbidden_field(tmp_path: Path) -> None:
    data = minimal_payload()
    data[BODY_FIELD] = "leaked"
    with pytest.raises(ValueError, match="forbidden evidence field"):
        check_minimal(tmp_path, data)


def test_minimal_evidence_rejects_an_unlisted_field(tmp_path: Path) -> None:
    data = minimal_payload()
    data["url"] = "https://wp.example/post/512"
    with pytest.raises(ValueError, match="unexpected fields"):
        check_minimal(tmp_path, data)


def test_minimal_evidence_enforces_the_fixed_model_condition(tmp_path: Path) -> None:
    data = minimal_payload()
    data["embedding_dimensions"] = 768
    with pytest.raises(ValueError, match="fixed PoC model condition"):
        check_minimal(tmp_path, data)


def test_minimal_failure_evidence_shares_the_failure_contract(tmp_path: Path) -> None:
    data = failure_payload("embedding")
    with pytest.raises(ValueError, match="status error"):
        check_minimal(tmp_path, data)
    verified = check_minimal(tmp_path, data, allow_failed_run=True)
    assert verified["failure_stage"] == "embedding"


ALLOWED_SEARCH_FIELDS = getattr(MODULE, "ALLOWED_SEARCH_FIELDS", frozenset())


def search_payload() -> dict:
    return {
        "run_id": RUN_ID,
        "target_git_commit": COMMIT,
        "config_id": CONFIG_ID,
        "captured_at": "2026-09-07T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.search_smoke",
        "exit_code": 0,
        "vm_state": dict(VM_STATE),
        "status": "ok",
        "article_id": 358,
        "query_source": "article_title",
        "query_sha256": "e" * 64,
        "result_count": 5,
        "requested_limit": 5,
        "applied_limit": 5,
        "top_article_id": 358,
        "top_chunk_index": 0,
        "source_metadata_present": True,
        "distance_absent": True,
        "request_id_present": True,
        "embed_ms": 480.5,
        "vector_ms": 12.25,
        "total_ms": 495.75,
    }


def check_search(tmp_path: Path, data: dict, allow_failed_run: bool = False) -> dict:
    return validate_evidence(
        write(tmp_path, data), COMMIT, 1, allow_failed_run, kind="search"
    )


def test_search_smoke_evidence_is_accepted(tmp_path: Path) -> None:
    verified = check_search(tmp_path, search_payload())
    assert verified["top_article_id"] == 358


def test_search_allowlist_matches_what_the_search_smoke_produces() -> None:
    assert ALLOWED_SEARCH_FIELDS == set(search_payload())


def test_search_evidence_is_rejected_under_other_kinds(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unexpected fields"):
        check(tmp_path / "a", search_payload())
    with pytest.raises(ValueError, match="unexpected fields"):
        check_minimal(tmp_path / "b", search_payload())


def test_search_evidence_requires_the_target_to_be_the_top_hit(tmp_path: Path) -> None:
    data = search_payload()
    data["top_article_id"] = 999
    with pytest.raises(ValueError, match="top search hit"):
        check_search(tmp_path, data)


def test_search_evidence_requires_distance_to_be_absent(tmp_path: Path) -> None:
    data = search_payload()
    data["distance_absent"] = False
    with pytest.raises(ValueError, match="distance"):
        check_search(tmp_path, data)


def test_search_evidence_requires_the_applied_limit_to_hold(tmp_path: Path) -> None:
    data = search_payload()
    data["result_count"] = 9
    with pytest.raises(ValueError, match="applied_limit"):
        check_search(tmp_path, data)


def test_search_evidence_rejects_a_query_text_field(tmp_path: Path) -> None:
    data = search_payload()
    data[QUERY_FIELD] = "leaked full query"
    with pytest.raises(ValueError, match="forbidden evidence field"):
        check_search(tmp_path, data)


def test_search_evidence_requires_a_digest_not_the_query(tmp_path: Path) -> None:
    data = search_payload()
    data["query_sha256"] = "not-a-digest"
    with pytest.raises(ValueError, match="query_sha256"):
        check_search(tmp_path, data)


def test_search_failure_stage_is_accepted(tmp_path: Path) -> None:
    data = failure_payload("search")
    verified = check_search(tmp_path, data, allow_failed_run=True)
    assert verified["failure_stage"] == "search"


ALLOWED_PHASE2_FIELDS = getattr(MODULE, "ALLOWED_PHASE2_FIELDS", frozenset())


def phase2_configuration(config_id: str = "chunk800-overlap0", total_ms: float = 5000.0) -> dict:
    return {
        "config_id": config_id,
        "chunk_size": 800,
        "chunk_overlap": 0,
        "chunk_count": 7,
        "embedding_count": 7,
        "character_total": 5000,
        "overlap_duplicated_characters": 0,
        "embedding_total_ms": total_ms - 10.0,
        "repository_write_ms": 10.0,
        "total_ms": total_ms,
        "elapsed_ms": total_ms + 1.0,
        "within_article_budget": total_ms <= 30_000,
        "model_id": FIXED_MODEL_ID,
        "model_revision": FIXED_REVISION,
        "dimensions": 1024,
    }


def phase2_payload() -> dict:
    return {
        "run_id": RUN_ID,
        "target_git_commit": COMMIT,
        "config_id": "phase2-dopen01-comparison",
        "captured_at": "2026-09-07T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.phase2_runner",
        "exit_code": 0,
        "vm_state": dict(VM_STATE),
        "status": "ok",
        "article_id": 358,
        "configuration_count": 2,
        "configurations": [
            phase2_configuration("chunk800-overlap0"),
            phase2_configuration("chunk800-overlap150"),
        ],
        "final_configuration": "chunk800-overlap150",
        "article_budget_ms": 30_000,
        # The measurement leaves its last candidate in the index, so the run puts
        # the runtime baseline back before reporting success.
        "end_state_configuration": "chunk800-overlap0",
        "restore_status": "restored",
        "restore": {
            "chunk_count": 7,
            "embedding_total_ms": 4800.0,
            "repository_write_ms": 10.0,
            "total_ms": 4815.0,
            "within_article_budget": True,
        },
    }


def check_phase2(tmp_path: Path, data: dict, allow_failed_run: bool = False) -> dict:
    return validate_evidence(
        write(tmp_path, data), COMMIT, 1, allow_failed_run, kind="phase2"
    )


def test_phase2_evidence_is_accepted(tmp_path: Path) -> None:
    verified = check_phase2(tmp_path, phase2_payload())
    assert verified["configuration_count"] == 2


def test_phase2_allowlist_matches_what_the_runner_produces() -> None:
    assert ALLOWED_PHASE2_FIELDS == set(phase2_payload())


def test_phase2_evidence_is_rejected_under_other_kinds(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unexpected fields"):
        check(tmp_path / "a", phase2_payload())
    with pytest.raises(ValueError, match="unexpected fields"):
        check_search(tmp_path / "b", phase2_payload())


def test_phase2_requires_at_most_six_configurations(tmp_path: Path) -> None:
    data = phase2_payload()
    data["configurations"] = [
        phase2_configuration(f"chunk{800 + index}-overlap0") for index in range(7)
    ]
    data["configuration_count"] = 7
    data["final_configuration"] = data["configurations"][-1]["config_id"]
    with pytest.raises(ValueError, match="six"):
        check_phase2(tmp_path, data)


def test_phase2_configuration_count_must_match(tmp_path: Path) -> None:
    data = phase2_payload()
    data["configuration_count"] = 5
    with pytest.raises(ValueError, match="configuration_count"):
        check_phase2(tmp_path, data)


def test_phase2_final_configuration_must_be_measured(tmp_path: Path) -> None:
    data = phase2_payload()
    data["final_configuration"] = "chunk9999-overlap0"
    with pytest.raises(ValueError, match="final_configuration"):
        check_phase2(tmp_path, data)


def test_phase2_rejects_a_configuration_carrying_chunk_text(tmp_path: Path) -> None:
    data = phase2_payload()
    data["configurations"][0][BODY_FIELD] = "leaked"
    with pytest.raises(ValueError, match="forbidden evidence field"):
        check_phase2(tmp_path, data)


def test_phase2_budget_flag_must_agree_with_the_measured_total(tmp_path: Path) -> None:
    data = phase2_payload()
    data["configurations"][0]["total_ms"] = 40_000.0
    data["configurations"][0]["within_article_budget"] = True
    with pytest.raises(ValueError, match="within_article_budget"):
        check_phase2(tmp_path, data)


ALLOWED_MIGRATION_FIELDS = getattr(MODULE, "ALLOWED_MIGRATION_FIELDS", frozenset())
ALLOWED_MIGRATION_FAILURE_FIELDS = getattr(
    MODULE, "ALLOWED_MIGRATION_FAILURE_FIELDS", frozenset()
)
ALLOWED_RESTORE_STATUSES = getattr(MODULE, "ALLOWED_RESTORE_STATUSES", frozenset())


def migration_write() -> dict:
    return {
        "article_id": 358,
        "chunk_count": 7,
        "embedding_total_ms": 4800.0,
        "repository_write_ms": 12.5,
        "total_ms": 4820.0,
        "within_article_budget": True,
    }


def migration_payload() -> dict:
    return {
        "run_id": RUN_ID,
        "target_git_commit": COMMIT,
        "config_id": "embedding-migration",
        "captured_at": "2026-09-08T00:00:00+00:00",
        "execution_command": "python -m arbw_poc.migration_batch",
        "exit_code": 0,
        "vm_state": dict(VM_STATE),
        "status": "ok",
        "model_id": FIXED_MODEL_ID,
        "model_revision": FIXED_REVISION,
        "dimensions": 1024,
        "steps_completed": [
            "preflight",
            "reindex",
            "search",
            "phase2",
            "restore",
            "final_search",
        ],
        "reindex": migration_write(),
        "search": {"article_id": 358, "top_article_id": 358, "result_count": 5},
        "phase2": {"configuration_count": 6, "final_configuration": "chunk900-overlap0"},
        "restore": migration_write(),
        "final_search": {"article_id": 358, "top_article_id": 358, "result_count": 5},
    }


def check_migration(tmp_path: Path, data: dict, allow_failed_run: bool = False) -> dict:
    return validate_evidence(
        write(tmp_path, data), COMMIT, 1, allow_failed_run, kind="migration"
    )


def test_migration_evidence_is_accepted(tmp_path: Path) -> None:
    verified = check_migration(tmp_path, migration_payload())
    assert verified["final_search"]["top_article_id"] == 358


def test_migration_allowlist_matches_what_the_batch_produces() -> None:
    assert ALLOWED_MIGRATION_FIELDS == set(migration_payload())


def test_migration_evidence_requires_the_full_step_order(tmp_path: Path) -> None:
    data = migration_payload()
    data["steps_completed"] = ["preflight", "reindex", "search", "phase2"]
    with pytest.raises(ValueError, match="required order"):
        check_migration(tmp_path, data)


def test_migration_evidence_requires_the_restore_before_the_final_search(
    tmp_path: Path,
) -> None:
    data = migration_payload()
    data["steps_completed"] = [
        "preflight",
        "reindex",
        "search",
        "phase2",
        "final_search",
        "restore",
    ]
    with pytest.raises(ValueError, match="required order"):
        check_migration(tmp_path, data)


def test_migration_final_search_must_find_the_article(tmp_path: Path) -> None:
    data = migration_payload()
    data["final_search"]["top_article_id"] = 999
    with pytest.raises(ValueError, match="top search hit"):
        check_migration(tmp_path, data)


def test_migration_final_search_must_return_a_result(tmp_path: Path) -> None:
    data = migration_payload()
    data["final_search"]["result_count"] = 0
    with pytest.raises(ValueError, match="no result"):
        check_migration(tmp_path, data)


def test_migration_restore_must_report_a_real_write(tmp_path: Path) -> None:
    data = migration_payload()
    data["restore"]["chunk_count"] = 0
    with pytest.raises(ValueError, match="chunk_count"):
        check_migration(tmp_path, data)


def test_migration_evidence_rejects_article_text(tmp_path: Path) -> None:
    data = migration_payload()
    data["restore"][BODY_FIELD] = "leaked"
    with pytest.raises(ValueError, match="forbidden evidence field"):
        check_migration(tmp_path, data)


def migration_failure_payload(restore_status: str = "restored") -> dict:
    return {
        "run_id": RUN_ID,
        "target_git_commit": COMMIT,
        "config_id": "embedding-migration",
        "captured_at": None,
        "execution_command": "python -m arbw_poc.migration_batch",
        "exit_code": 1,
        "vm_state": dict(VM_STATE),
        "status": "error",
        "error_type": "RuntimeError",
        "failure_stage": "repository",
        "steps_completed": ["preflight", "reindex", "search"],
        "restore_status": restore_status,
    }


def test_migration_failure_evidence_reports_the_restore_outcome(tmp_path: Path) -> None:
    for status in sorted(ALLOWED_RESTORE_STATUSES):
        verified = check_migration(
            tmp_path / status, migration_failure_payload(status), allow_failed_run=True
        )
        assert verified["restore_status"] == status
        assert verified["failure_stage"] == "repository"


def test_migration_failure_evidence_rejects_an_unknown_restore_status(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="restore_status"):
        check_migration(
            tmp_path,
            migration_failure_payload("postgresql://leaked"),
            allow_failed_run=True,
        )


def test_migration_failure_evidence_requires_a_prefix_of_the_step_order(
    tmp_path: Path,
) -> None:
    data = migration_failure_payload()
    data["steps_completed"] = ["search", "preflight"]
    with pytest.raises(ValueError, match="required order"):
        check_migration(tmp_path, data, allow_failed_run=True)


def test_migration_failure_fields_extend_the_shared_failure_contract() -> None:
    assert ALLOWED_FAILURE_FIELDS < ALLOWED_MIGRATION_FAILURE_FIELDS
    assert ALLOWED_MIGRATION_FAILURE_FIELDS - ALLOWED_FAILURE_FIELDS == {
        "steps_completed",
        "restore_status",
    }


def test_other_kinds_keep_the_narrow_failure_contract(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unexpected fields"):
        check(tmp_path, migration_failure_payload(), allow_failed_run=True)


def test_real_migration_failure_evidence_is_verifiable(tmp_path: Path) -> None:
    """The manifest arbw_poc.migration_batch really writes must pass the
    verifier, so a Phase 2 failure is never rejected as malformed evidence."""
    from arbw_poc import migration_batch

    error = migration_batch.MigrationStepError(
        step="phase2",
        stage="repository",
        cause=RuntimeError("postgresql://arbw:pw@10.0.0.2/arbw_poc is unreachable"),
        steps_completed=("preflight", "reindex", "search"),
        restore_status=migration_batch.RESTORE_FAILED,
    )
    data = migration_failure_payload()
    data.update(migration_batch.failure_report(error))
    verified = check_migration(tmp_path, data, allow_failed_run=True)
    assert verified["restore_status"] == migration_batch.RESTORE_FAILED
    assert "10.0.0.2" not in json.dumps(verified, ensure_ascii=False)


# --- the digest must not reach a GitHub Actions log ----------------------------
#
# The Step Summary no longer prints it, but wordpress_real_article_smoke.sh runs
# this verifier twice - once in the guest, once on the host - and both runs write
# to the orchestrator's stdout, which is the Actions step log. print_summary was
# still echoing the top-level model_revision, so the Ollama manifest digest was
# reaching GitHub by that route.

DIGEST_VALUE = FIXED_REVISION


def summary_output(capsys, data: dict) -> str:
    MODULE.print_summary(data)
    return capsys.readouterr().out


def test_migration_summary_never_prints_the_digest_value(capsys) -> None:
    output = summary_output(capsys, migration_payload())
    assert DIGEST_VALUE not in output
    # The non-sensitive identity stays, and the pinned revision is still
    # reported as present rather than dropped without trace.
    assert f"model_id={FIXED_MODEL_ID}" in output
    assert "model_revision=configured" in output


def test_minimal_summary_never_prints_the_digest_value(capsys) -> None:
    output = summary_output(capsys, minimal_payload())
    assert DIGEST_VALUE not in output
    assert f"model_id={FIXED_MODEL_ID}" in output
    assert "model_revision=configured" in output


def test_ingest_article_summary_never_prints_the_digest_value(capsys) -> None:
    output = summary_output(capsys, payload())
    assert DIGEST_VALUE not in output
    assert "articles[0].model_id=" in output
    assert "articles[0].model_revision=configured" in output


def test_the_verifier_cli_never_prints_the_digest(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path the orchestrator actually runs, guest side and host side."""
    path = write(tmp_path, migration_payload())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "verify_wordpress_evidence.py",
            "--expected-commit",
            COMMIT,
            "--kind",
            "migration",
            str(path),
        ],
    )
    assert MODULE.main() == 0
    captured = capsys.readouterr()
    assert DIGEST_VALUE not in captured.out
    assert DIGEST_VALUE not in captured.err
    assert "WORDPRESS_EVIDENCE=verified" in captured.out


def test_the_redaction_is_declared_once_for_every_summary_field() -> None:
    """One rule, so a new summary field cannot reintroduce the leak."""
    assert MODULE.REDACTED_SUMMARY_FIELDS == frozenset({"model_revision"})
    assert MODULE.summary_value("model_revision", DIGEST_VALUE) == "configured"
    assert MODULE.summary_value("model_id", FIXED_MODEL_ID) == FIXED_MODEL_ID


def test_the_evidence_file_still_carries_the_pinned_revision(tmp_path: Path) -> None:
    """Redaction is a display rule: identity checking and pgvector are unchanged."""
    verified = check_migration(tmp_path, migration_payload())
    assert verified["model_revision"] == DIGEST_VALUE
