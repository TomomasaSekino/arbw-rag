"""Tests for the ordered embedding-migration batch.

Moving embedding to Ollama changes the generation condition, so the vectors
already in pgvector are stale. The batch therefore runs as one ordered unit:
preflight, re-index article 358, search, re-measure Phase 2, restore the
baseline index, and search once more against what is actually left behind.

Two orderings are safety properties rather than conveniences:

* nothing may touch the index before the Ollama preflight has succeeded, and
* the batch may not end with the last Phase 2 candidate still in the index,
  because that is not the configuration the verified search ran against.
"""
import json

import pytest

from arbw_poc import migration_batch
from arbw_poc.embedding_client import ModelIdentity
from arbw_poc.generation import FIXED_DIMENSIONS, FIXED_MODEL_ID


DIGEST = "9" * 64
COMMIT = "a" * 40
VM_STATE = {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}


def context() -> object:
    return migration_batch.MigrationContext(
        run_id="migration-1",
        target_git_commit=COMMIT,
        execution_command="python -m arbw_poc.migration_batch",
        vm_state=dict(VM_STATE),
    )


def baseline_measurement(article_id: int = 358) -> dict:
    return {
        "article_id": article_id,
        "chunk_count": 7,
        "embedding_total_ms": 100.0,
        "repository_write_ms": 5.0,
        "total_ms": 105.0,
        "within_article_budget": True,
    }


class StepRecorder:
    """Stands in for every step so the batch order is observable."""

    def __init__(self) -> None:
        self.order: list[str] = []

    async def preflight(self):
        self.order.append("preflight")
        return ModelIdentity(FIXED_MODEL_ID, DIGEST, FIXED_DIMENSIONS)

    async def reindex(self):
        self.order.append("reindex")
        return baseline_measurement()

    async def search(self):
        self.order.append("search")
        return {"article_id": 358, "top_article_id": 358, "result_count": 5}

    async def phase2(self):
        self.order.append("phase2")
        return {"configuration_count": 2, "final_configuration": "chunk800-overlap0"}

    async def restore(self):
        self.order.append("restore")
        return baseline_measurement()

    async def final_search(self):
        self.order.append("final_search")
        return {"article_id": 358, "top_article_id": 358, "result_count": 5}


def steps(recorder: StepRecorder) -> dict:
    return {
        "preflight": recorder.preflight,
        "reindex": recorder.reindex,
        "search": recorder.search,
        "phase2": recorder.phase2,
        "restore": recorder.restore,
        "final_search": recorder.final_search,
    }


def failing(recorder: StepRecorder, name: str, message: str):
    async def step():
        recorder.order.append(name)
        raise RuntimeError(message)

    return step


async def test_the_batch_runs_the_steps_in_the_required_order() -> None:
    recorder = StepRecorder()
    evidence = await migration_batch.run_migration(steps(recorder), context())

    assert recorder.order == [
        "preflight",
        "reindex",
        "search",
        "phase2",
        "restore",
        "final_search",
    ]
    assert migration_batch.STEP_ORDER == (
        "preflight",
        "reindex",
        "search",
        "phase2",
        "restore",
        "final_search",
    )
    assert evidence["status"] == "ok"
    assert evidence["steps_completed"] == list(migration_batch.STEP_ORDER)


async def test_search_never_runs_before_the_reindex() -> None:
    """The whole point of the batch: stale vectors must be replaced first."""
    recorder = StepRecorder()
    await migration_batch.run_migration(steps(recorder), context())
    assert recorder.order.index("reindex") < recorder.order.index("search")


async def test_the_baseline_search_runs_before_phase2() -> None:
    recorder = StepRecorder()
    await migration_batch.run_migration(steps(recorder), context())
    assert recorder.order.index("search") < recorder.order.index("phase2")


async def test_phase2_is_followed_by_a_baseline_restore() -> None:
    """run_phase2 leaves the last candidate in the index, so it is rewritten."""
    recorder = StepRecorder()
    await migration_batch.run_migration(steps(recorder), context())
    assert recorder.order.index("phase2") < recorder.order.index("restore")


async def test_the_final_search_runs_after_the_baseline_restore() -> None:
    """The last thing verified must be the state the batch actually leaves."""
    recorder = StepRecorder()
    evidence = await migration_batch.run_migration(steps(recorder), context())
    assert recorder.order.index("restore") < recorder.order.index("final_search")
    assert recorder.order[-1] == "final_search"
    assert evidence["final_search"]["top_article_id"] == 358
    assert evidence["final_search"]["result_count"] >= 1


async def test_a_failed_preflight_stops_before_touching_the_index() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["preflight"] = failing(recorder, "preflight", "ollama unreachable")
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())

    assert recorder.order == ["preflight"]
    stage, _cause = migration_batch.resolve_failure(excinfo.value)
    assert stage == migration_batch.STAGE_EMBEDDING
    # No baseline was written, so there is nothing to put back.
    assert excinfo.value.restore_status == migration_batch.RESTORE_NOT_REQUIRED


async def test_a_failed_reindex_stops_before_search() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["reindex"] = failing(recorder, "reindex", "write failed")
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())
    assert "search" not in recorder.order
    assert "phase2" not in recorder.order
    assert "restore" not in recorder.order
    assert excinfo.value.restore_status == migration_batch.RESTORE_NOT_REQUIRED


async def test_a_failed_phase2_still_restores_the_baseline() -> None:
    """Phase 2 writes candidate after candidate, so a failure leaves one behind."""
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["phase2"] = failing(recorder, "phase2", "candidate write failed")
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())

    assert recorder.order == ["preflight", "reindex", "search", "phase2", "restore"]
    stage, _cause = migration_batch.resolve_failure(excinfo.value)
    assert stage == migration_batch.STAGE_REPOSITORY
    assert excinfo.value.step == "phase2"
    assert excinfo.value.restore_status == migration_batch.RESTORE_COMPLETED
    assert excinfo.value.steps_completed == ("preflight", "reindex", "search")


async def test_a_failed_search_still_restores_the_baseline() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["search"] = failing(recorder, "search", "no result")
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())
    assert recorder.order == ["preflight", "reindex", "search", "restore"]
    assert excinfo.value.restore_status == migration_batch.RESTORE_COMPLETED


async def test_a_failed_restore_does_not_hide_the_original_failure() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["phase2"] = failing(recorder, "phase2", "candidate write failed")
    plan["restore"] = failing(recorder, "restore", "database is gone")
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())

    assert recorder.order == ["preflight", "reindex", "search", "phase2", "restore"]
    # The reported failure is still Phase 2, not the cleanup that followed it.
    assert excinfo.value.step == "phase2"
    stage, cause = migration_batch.resolve_failure(excinfo.value)
    assert stage == migration_batch.STAGE_REPOSITORY
    assert str(cause) == "candidate write failed"
    # ...and the cleanup failure stays identifiable on its own.
    assert excinfo.value.restore_status == migration_batch.RESTORE_FAILED


async def test_a_restore_step_failing_on_its_own_is_reported_as_a_restore_failure() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["restore"] = failing(recorder, "restore", "database is gone")
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())
    assert recorder.order == ["preflight", "reindex", "search", "phase2", "restore"]
    assert excinfo.value.step == "restore"
    assert excinfo.value.restore_status == migration_batch.RESTORE_FAILED


async def test_a_failed_final_search_reports_the_baseline_as_restored() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["final_search"] = failing(recorder, "final_search", "no result")
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())
    assert excinfo.value.step == "final_search"
    assert excinfo.value.restore_status == migration_batch.RESTORE_COMPLETED
    assert recorder.order.count("restore") == 1


async def test_failure_reporting_carries_no_sensitive_text() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)
    plan["phase2"] = failing(
        recorder, "phase2", "postgresql://arbw:pw@10.0.0.2/arbw_poc is unreachable"
    )
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())
    report = migration_batch.failure_report(excinfo.value)
    serialized = json.dumps(report, ensure_ascii=False)
    for forbidden in ("postgresql://", "http://", "Instruct:", "10.0.0.2"):
        assert forbidden not in serialized
    assert report["restore_status"] in migration_batch.RESTORE_STATUSES
    assert report["steps_completed"] == ["preflight", "reindex", "search"]
    assert report["failure_stage"] == migration_batch.STAGE_REPOSITORY


async def test_evidence_records_the_resolved_identity_and_stays_safe() -> None:
    evidence = await migration_batch.run_migration(steps(StepRecorder()), context())

    assert set(evidence) == migration_batch.EVIDENCE_FIELDS
    assert evidence["model_id"] == FIXED_MODEL_ID
    assert evidence["model_revision"] == DIGEST
    assert evidence["dimensions"] == FIXED_DIMENSIONS
    assert evidence["reindex"]["article_id"] == 358
    assert evidence["restore"]["article_id"] == 358
    assert evidence["search"]["top_article_id"] == 358
    assert evidence["final_search"]["top_article_id"] == 358
    assert evidence["phase2"]["configuration_count"] == 2

    serialized = json.dumps(evidence, ensure_ascii=False)
    for forbidden in ("Instruct:", "http://", "postgresql://"):
        assert forbidden not in serialized


def test_the_batch_never_reads_the_acceptance_dataset() -> None:
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / "arbw_poc" / "migration_batch.py"
    ).read_text(encoding="utf-8")
    assert "acceptance" not in source


def test_the_restore_step_rewrites_the_same_runtime_baseline_as_the_reindex() -> None:
    """restore and reindex must write the same configuration, or the final
    search would verify something the rest of the PoC does not run under."""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / "arbw_poc" / "migration_batch.py"
    ).read_text(encoding="utf-8")
    # One definition, used by both steps, so they cannot drift apart.
    assert source.count("configuration(settings.chunk_size, settings.chunk_overlap)") == 1
    assert "async def write_runtime_baseline(" in source


async def test_verifier_migration_allowlist_matches_the_real_output() -> None:
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "verify_wordpress_evidence",
        root / "poc" / "scripts" / "verify_wordpress_evidence.py",
    )
    assert spec is not None and spec.loader is not None
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)

    evidence = await migration_batch.run_migration(steps(StepRecorder()), context())
    assert set(evidence) == verifier.ALLOWED_MIGRATION_FIELDS
    assert verifier.MIGRATION_STEP_ORDER == list(migration_batch.STEP_ORDER)
    assert verifier.ALLOWED_RESTORE_STATUSES == migration_batch.RESTORE_STATUSES


# --- the shape the real measurement returns -----------------------------------
#
# Run 34239083705 attempt 3 completed every step and then failed with a bare
# KeyError while the success evidence was being assembled. The migration asks
# each baseline write for an article_id; phase2_runner.measure_configuration_run
# reports the configuration it measured, not which article it measured. These
# tests drive the real measurement so the two shapes cannot drift apart again.

ARTICLE_ID = 358
BODY_MARKER = "confidential body marker"


def article_snapshot(paragraphs: int = 3) -> object:
    from datetime import datetime, timezone

    from arbw_poc import phase2_runner

    filler = "x" * 900
    body = "".join(
        f"<h2>Heading {index}</h2><p>{BODY_MARKER} {filler}</p>"
        for index in range(paragraphs)
    )
    timestamp = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return phase2_runner.ArticleSnapshot(
        article_id=ARTICLE_ID,
        source_url="https://wp.example/post/358",
        title="Sample Title",
        category_ids=(2,),
        tag_ids=(7,),
        modified_at=timestamp,
        fetched_at=timestamp,
        raw_html=f"<h1>Title</h1>{body}",
    )


class FakeEmbedder:
    async def embed(self, texts, _input_type, request_id):
        from arbw_poc.embedding_client import EmbeddingResponse

        return EmbeddingResponse(
            vectors=[[0.0] * FIXED_DIMENSIONS for _ in texts],
            model_id=FIXED_MODEL_ID,
            model_revision=DIGEST,
            dimensions=FIXED_DIMENSIONS,
            latency_ms=12.5,
            request_id=request_id,
        )


class FakeRepository:
    def __init__(self) -> None:
        self.writes: list[tuple] = []

    def replace_article(self, *args):
        self.writes.append(args)


class FakeSettings:
    """Only the fields build_steps reads."""

    database_dsn = "postgresql://example/arbw_poc"
    chunk_size = 800
    chunk_overlap = 0
    search_limit = 5


async def real_measurement() -> dict:
    from arbw_poc.chunk_tuning import configuration
    from arbw_poc.phase2_runner import measure_configuration_run

    return await measure_configuration_run(
        article_snapshot(),
        configuration(800, 0),
        FakeEmbedder(),
        FakeRepository(),
        "migration-1:reindex",
    )


async def test_a_real_measurement_completes_the_migration_baseline_block() -> None:
    """The attempt 3 defect: the measurement carries no article_id of its own."""
    measurement = await real_measurement()
    assert "article_id" not in measurement

    evidence = migration_batch.baseline_evidence(ARTICLE_ID, measurement)
    assert set(evidence) == set(migration_batch.BASELINE_FIELDS)
    assert evidence["article_id"] == ARTICLE_ID
    assert evidence["chunk_count"] >= 1
    # Only counts and timings are carried over: no chunk text, no vectors.
    assert BODY_MARKER not in json.dumps(evidence, ensure_ascii=False)


@pytest.fixture
def bound_steps(monkeypatch: pytest.MonkeyPatch) -> dict:
    """The real build_steps, with the services replaced by fakes."""
    monkeypatch.setattr(
        migration_batch, "build_embedding_client", lambda _settings: FakeEmbedder()
    )
    monkeypatch.setattr(migration_batch, "Repository", lambda _dsn: FakeRepository())
    monkeypatch.setattr(
        migration_batch,
        "load_article_snapshot",
        lambda _dsn, _article_id: article_snapshot(),
    )
    return migration_batch.build_steps(FakeSettings(), context(), ARTICLE_ID)


async def test_the_real_step_bindings_produce_a_complete_baseline_block(
    bound_steps: dict,
) -> None:
    """reindex and restore must both hand the assembly a usable block."""
    for label in ("reindex", "restore"):
        block = await bound_steps[label]()
        assert set(block) == set(migration_batch.BASELINE_FIELDS), label
        assert block["article_id"] == ARTICLE_ID, label
        assert BODY_MARKER not in json.dumps(block, ensure_ascii=False), label


class RealisticRecorder(StepRecorder):
    """StepRecorder, but the baseline steps return what the real batch returns."""

    async def reindex(self):
        self.order.append("reindex")
        return migration_batch.baseline_evidence(ARTICLE_ID, await real_measurement())

    async def restore(self):
        self.order.append("restore")
        return migration_batch.baseline_evidence(ARTICLE_ID, await real_measurement())


async def test_success_evidence_is_built_from_the_real_measurement_shape() -> None:
    recorder = RealisticRecorder()
    evidence = await migration_batch.run_migration(steps(recorder), context())

    assert evidence["status"] == "ok"
    assert evidence["steps_completed"] == list(migration_batch.STEP_ORDER)
    assert len(evidence["steps_completed"]) == 6
    assert evidence["reindex"]["article_id"] == ARTICLE_ID
    assert evidence["restore"]["article_id"] == ARTICLE_ID
    assert set(evidence["reindex"]) == set(migration_batch.BASELINE_FIELDS)
    assert set(evidence["restore"]) == set(migration_batch.BASELINE_FIELDS)
    serialized = json.dumps(evidence, ensure_ascii=False)
    for forbidden in (BODY_MARKER, "postgresql://", "http://", "Instruct:"):
        assert forbidden not in serialized


async def test_a_successful_run_ends_on_the_restored_baseline() -> None:
    recorder = RealisticRecorder()
    await migration_batch.run_migration(steps(recorder), context())
    assert recorder.order.index("restore") < recorder.order.index("final_search")
    assert recorder.order[-1] == "final_search"


# --- assembling the success evidence is part of the batch ----------------------


async def test_a_broken_step_result_no_longer_escapes_as_a_bare_error() -> None:
    """Reproduces attempt 3: every step ran, then the assembly hit a KeyError."""
    recorder = StepRecorder()
    plan = steps(recorder)

    async def reindex_without_article_id():
        recorder.order.append("reindex")
        block = baseline_measurement()
        del block["article_id"]
        return block

    plan["reindex"] = reindex_without_article_id
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())

    assert recorder.order == list(migration_batch.STEP_ORDER)
    stage, cause = migration_batch.resolve_failure(excinfo.value)
    assert isinstance(cause, KeyError)
    assert stage == migration_batch.STAGE_UNKNOWN
    # The point of the fix: how far the run got is not erased by the assembly.
    assert excinfo.value.step == migration_batch.EVIDENCE_STEP
    assert excinfo.value.steps_completed == migration_batch.STEP_ORDER
    assert excinfo.value.restore_status == migration_batch.RESTORE_COMPLETED


async def test_an_assembly_failure_reports_safely() -> None:
    recorder = StepRecorder()
    plan = steps(recorder)

    async def phase2_missing_a_field():
        recorder.order.append("phase2")
        return {"configuration_count": 2}

    plan["phase2"] = phase2_missing_a_field
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())

    report = migration_batch.failure_report(excinfo.value)
    assert report["steps_completed"] == list(migration_batch.STEP_ORDER)
    assert report["restore_status"] == migration_batch.RESTORE_COMPLETED
    assert report["error_type"] == "KeyError"
    serialized = json.dumps(report, ensure_ascii=False)
    for forbidden in ("postgresql://", "http://", "Instruct:", BODY_MARKER):
        assert forbidden not in serialized


async def test_an_assembly_failure_still_passes_the_evidence_verifier(tmp_path) -> None:
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "verify_wordpress_evidence",
        root / "poc" / "scripts" / "verify_wordpress_evidence.py",
    )
    assert spec is not None and spec.loader is not None
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)

    recorder = StepRecorder()
    plan = steps(recorder)

    async def final_search_missing_a_field():
        recorder.order.append("final_search")
        return {"article_id": 358}

    plan["final_search"] = final_search_missing_a_field
    with pytest.raises(Exception) as excinfo:
        await migration_batch.run_migration(plan, context())

    failure = {
        "run_id": "migration-1",
        "target_git_commit": COMMIT,
        "config_id": "embedding-migration",
        "captured_at": None,
        "execution_command": "python -m arbw_poc.migration_batch",
        "exit_code": 1,
        "vm_state": dict(VM_STATE),
        "status": "error",
        **migration_batch.failure_report(excinfo.value),
    }
    path = tmp_path / "migration.json"
    path.write_text(json.dumps(failure, ensure_ascii=False), encoding="utf-8")
    verified = verifier.validate_evidence(path, COMMIT, 1, True, kind="migration")
    assert verified["steps_completed"] == list(migration_batch.STEP_ORDER)
    assert verified["restore_status"] == migration_batch.RESTORE_COMPLETED


def test_the_phase2_measurement_contract_is_unchanged() -> None:
    """The completion belongs to the migration, not to the shared measurement."""
    from pathlib import Path

    from arbw_poc import phase2_runner

    source = (
        Path(__file__).resolve().parents[1] / "arbw_poc" / "phase2_runner.py"
    ).read_text(encoding="utf-8")
    measurement = source[source.index("async def measure_configuration_run") :]
    measurement = measurement[: measurement.index("\nasync def run_phase2")]
    assert "article_id" not in measurement.split("return {", 1)[1]
    # Standalone Phase 2 keeps recording the article once, at the top of its run.
    assert "article_id" in phase2_runner.EVIDENCE_FIELDS
