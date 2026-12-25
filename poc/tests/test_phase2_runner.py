"""Tests for the Phase 2 step 5 real-machine measurement.

Each DOPEN-01 candidate re-chunks the same stored article snapshot, embeds every
chunk through the real Embedding service and writes to pgvector, timing the
article as a single unit so the NFR-PERF-03 30-second condition can be judged.
"""
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from arbw_poc import chunk_tuning, phase2_runner
from arbw_poc.embedding_client import EmbeddingResponse
from arbw_poc.ingest import STAGE_EMBEDDING, STAGE_REPOSITORY


FIXED_MODEL_ID = "qwen3-embedding:0.6b"
FIXED_REVISION = "9999999999999999999999999999999999999999999999999999999999999999"
COMMIT = "a" * 40
VM_STATE = {"aixiac": "stopped", "arbw-poc": "running", "poc": "running_unchanged"}
BODY_MARKER = "confidential body marker"

CONFIGURATION_FIELDS = {
    "config_id",
    "chunk_size",
    "chunk_overlap",
    "chunk_count",
    "embedding_count",
    "character_total",
    "overlap_duplicated_characters",
    "embedding_total_ms",
    "repository_write_ms",
    "total_ms",
    "elapsed_ms",
    "within_article_budget",
    "model_id",
    "model_revision",
    "dimensions",
}


def snapshot(paragraphs: int = 4) -> object:
    body = "".join(
        f"<h2>Heading {index}</h2><p>{BODY_MARKER} {'x' * 900}</p>" for index in range(paragraphs)
    )
    timestamp = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return phase2_runner.ArticleSnapshot(
        article_id=358,
        source_url="https://wp.example/post/358",
        title="Sample Title",
        category_ids=(2,),
        tag_ids=(7,),
        modified_at=timestamp,
        fetched_at=timestamp,
        raw_html=f"<h1>Title</h1>{body}",
    )


class RecordingEmbedder:
    def __init__(self, latency_ms: float = 5239.647) -> None:
        self.calls: list[list[str]] = []
        self._latency = latency_ms

    async def embed(self, texts, _input_type, request_id):
        self.calls.append(list(texts))
        response_vectors = [[0.0] * 1024 for _ in texts]
        return EmbeddingResponse(
            vectors=response_vectors,
            model_id=FIXED_MODEL_ID,
            model_revision=FIXED_REVISION,
            dimensions=1024,
            latency_ms=self._latency,
            request_id=request_id,
        )


class RecordingRepository:
    def __init__(self) -> None:
        self.writes: list[tuple] = []

    def replace_article(self, *args):
        self.writes.append(args)


def context() -> object:
    return phase2_runner.Phase2Context(
        run_id="phase2-1",
        target_git_commit=COMMIT,
        execution_command="python -m arbw_poc.phase2_runner",
        vm_state=dict(VM_STATE),
    )


async def test_each_configuration_rechunks_the_same_snapshot() -> None:
    article = snapshot()
    embedder = RecordingEmbedder()
    repository = RecordingRepository()
    configurations = chunk_tuning.build_configurations(article.raw_html)
    assert len(configurations) > 1

    evidence = await phase2_runner.run_phase2(
        article, configurations, embedder, repository, context()
    )

    assert evidence["article_id"] == 358
    assert evidence["configuration_count"] == len(configurations)
    measured = evidence["configurations"]
    assert [item["config_id"] for item in measured] == [
        item.config_id for item in configurations
    ]
    # Every configuration wrote the article once, from the same snapshot.
    assert len(repository.writes) == len(configurations)
    assert {write[0] for write in repository.writes} == {358}


async def test_all_chunks_are_embedded_for_every_configuration() -> None:
    article = snapshot()
    embedder = RecordingEmbedder()
    configurations = chunk_tuning.build_configurations(article.raw_html)
    evidence = await phase2_runner.run_phase2(
        article, configurations, embedder, RecordingRepository(), context()
    )
    expected = sum(item["chunk_count"] for item in evidence["configurations"])
    assert len(embedder.calls) == expected
    assert all(len(call) == 1 for call in embedder.calls)


async def test_measurement_reports_the_phase2_step5_timings() -> None:
    article = snapshot()
    evidence = await phase2_runner.run_phase2(
        article,
        chunk_tuning.build_configurations(article.raw_html),
        RecordingEmbedder(latency_ms=100.0),
        RecordingRepository(),
        context(),
    )
    for item in evidence["configurations"]:
        assert set(item) == CONFIGURATION_FIELDS
        assert item["embedding_total_ms"] == pytest.approx(item["chunk_count"] * 100.0, rel=1e-6)
        assert item["repository_write_ms"] >= 0
        # Step 5 quantity: wall clock across embedding and index insertion.
        assert item["total_ms"] >= item["repository_write_ms"]
        assert item["elapsed_ms"] >= item["total_ms"]
        assert item["model_id"] == FIXED_MODEL_ID
        assert item["dimensions"] == 1024


def test_article_budget_boundary_is_inclusive_at_thirty_seconds() -> None:
    assert phase2_runner.ARTICLE_BUDGET_MS == 30_000
    assert phase2_runner.within_article_budget(29_999.9) is True
    assert phase2_runner.within_article_budget(30_000.0) is True
    assert phase2_runner.within_article_budget(30_000.1) is False


async def test_article_budget_flag_follows_the_measured_wall_clock() -> None:
    article = snapshot()
    fast = await phase2_runner.run_phase2(
        article,
        [chunk_tuning.configuration(800, 0)],
        RecordingEmbedder(latency_ms=1.0),
        RecordingRepository(),
        context(),
    )
    measured = fast["configurations"][0]
    assert measured["within_article_budget"] is (
        measured["total_ms"] <= phase2_runner.ARTICLE_BUDGET_MS
    )
    assert measured["within_article_budget"] is True


async def test_evidence_never_carries_article_text_or_vectors() -> None:
    article = snapshot()
    evidence = await phase2_runner.run_phase2(
        article,
        chunk_tuning.build_configurations(article.raw_html),
        RecordingEmbedder(),
        RecordingRepository(),
        context(),
    )
    serialized = json.dumps(evidence, ensure_ascii=False)
    for leaked in (BODY_MARKER, "Sample Title", "wp.example"):
        assert leaked not in serialized
    # run_phase2 reports the candidates; the end state is added by the entry
    # point that actually restores the runtime baseline.
    assert set(evidence) == phase2_runner.EVIDENCE_FIELDS - set(
        phase2_runner.END_STATE_FIELDS
    )


async def test_embedding_failure_is_attributed_to_the_embedding_stage() -> None:
    class FailingEmbedder:
        async def embed(self, _texts, _input_type, _request_id):
            raise RuntimeError("embedding unavailable")

    article = snapshot()
    with pytest.raises(Exception) as excinfo:
        await phase2_runner.run_phase2(
            article,
            [chunk_tuning.configuration(800, 0)],
            FailingEmbedder(),
            RecordingRepository(),
            context(),
        )
    stage, _cause = phase2_runner.resolve_failure(excinfo.value)
    assert stage == STAGE_EMBEDDING


async def test_repository_failure_is_attributed_to_the_repository_stage() -> None:
    class FailingRepository:
        def replace_article(self, *_args):
            raise RuntimeError("write failed")

    article = snapshot()
    with pytest.raises(Exception) as excinfo:
        await phase2_runner.run_phase2(
            article,
            [chunk_tuning.configuration(800, 0)],
            RecordingEmbedder(),
            FailingRepository(),
            context(),
        )
    stage, _cause = phase2_runner.resolve_failure(excinfo.value)
    assert stage == STAGE_REPOSITORY


async def test_final_configuration_is_recorded_so_the_db_state_is_known() -> None:
    article = snapshot()
    configurations = chunk_tuning.build_configurations(article.raw_html)
    evidence = await phase2_runner.run_phase2(
        article, configurations, RecordingEmbedder(), RecordingRepository(), context()
    )
    assert evidence["final_configuration"] == configurations[-1].config_id


def test_gold_scaffold_carries_only_non_sensitive_chunk_identity() -> None:
    article = snapshot()
    scaffold = phase2_runner.gold_scaffold(article, chunk_tuning.configuration(800, 0))
    assert scaffold["article_id"] == 358
    assert scaffold["config_id"] == "chunk800-overlap0"
    assert scaffold["chunk_count"] == len(scaffold["chunks"])
    for entry in scaffold["chunks"]:
        assert set(entry) == {"article_id", "chunk_index", "chunk_sha256"}
        assert entry["article_id"] == 358
        assert len(entry["chunk_sha256"]) == 64
    serialized = json.dumps(scaffold, ensure_ascii=False)
    assert BODY_MARKER not in serialized


def test_gold_scaffold_matches_the_dataset_gold_chunk_fields() -> None:
    from arbw_poc.dataset import GOLD_CHUNK_FIELDS

    article = snapshot()
    scaffold = phase2_runner.gold_scaffold(article, chunk_tuning.configuration(800, 0))
    assert set(scaffold["chunks"][0]) == GOLD_CHUNK_FIELDS


def test_phase2_uses_article_level_gold_as_the_primary_comparison() -> None:
    """Chunk indices move between configurations, so they cannot be the primary key."""
    assert phase2_runner.PRIMARY_GOLD_FIELD == "gold_article_ids"
    assert phase2_runner.CHUNK_GOLD_IS_CONFIGURATION_DEPENDENT is True


def test_runner_never_reads_the_acceptance_dataset() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "arbw_poc" / "phase2_runner.py"
    ).read_text(encoding="utf-8")
    assert "acceptance" not in source


async def test_verifier_phase2_allowlist_matches_the_real_runner_output() -> None:
    """Pins the verifier's literal allowlists against what the runner writes."""
    import importlib.util

    repository_root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "verify_wordpress_evidence",
        repository_root / "poc" / "scripts" / "verify_wordpress_evidence.py",
    )
    assert spec is not None and spec.loader is not None
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)

    article = snapshot()
    candidates = await phase2_runner.run_phase2(
        article,
        chunk_tuning.build_configurations(article.raw_html),
        RecordingEmbedder(),
        RecordingRepository(),
        context(),
    )
    # run_phase2 measures candidates; the standalone entry point adds the end
    # state, so the evidence the verifier sees is the two together.
    measurement = await phase2_runner.measure_configuration_run(
        article,
        chunk_tuning.configuration(800, 0),
        RecordingEmbedder(),
        RecordingRepository(),
        "phase2-1:restore",
    )
    evidence = {
        **candidates,
        **phase2_runner.end_state(
            chunk_tuning.configuration(800, 0),
            measurement,
            phase2_runner.RESTORE_COMPLETED,
        ),
    }
    assert set(evidence) == verifier.ALLOWED_PHASE2_FIELDS
    assert set(evidence["configurations"][0]) == verifier.ALLOWED_PHASE2_CONFIGURATION_FIELDS
    assert set(evidence["restore"]) == verifier.ALLOWED_PHASE2_RESTORE_FIELDS
    assert verifier.ARTICLE_BUDGET_MS == phase2_runner.ARTICLE_BUDGET_MS
    assert verifier.MAX_PHASE2_CONFIGURATIONS == chunk_tuning.MAX_CONFIGURATIONS

class SlowEmbedder:
    """Reports zero latency but actually takes time, so wall clock and the
    reported component diverge."""

    def __init__(self, sleep_seconds: float) -> None:
        self._sleep = sleep_seconds
        self.calls = 0

    async def embed(self, texts, _input_type, request_id):
        import asyncio

        self.calls += 1
        await asyncio.sleep(self._sleep)
        return EmbeddingResponse(
            vectors=[[0.0] * 1024 for _ in texts],
            model_id=FIXED_MODEL_ID,
            model_revision=FIXED_REVISION,
            dimensions=1024,
            latency_ms=0.0,
            request_id=request_id,
        )


async def test_total_ms_includes_overhead_between_embedding_calls() -> None:
    """The article timer is wall clock, not the sum of the reported components."""
    article = snapshot()
    config = chunk_tuning.configuration(800, 0)
    embedder = SlowEmbedder(sleep_seconds=0.02)

    evidence = await phase2_runner.run_phase2(
        article, [config], embedder, RecordingRepository(), context()
    )
    measured = evidence["configurations"][0]

    assert embedder.calls == measured["chunk_count"]
    assert measured["embedding_total_ms"] == 0.0
    assert measured["repository_write_ms"] < 20.0
    # Every component the runner reports is zero-ish, yet the article really
    # took at least 20ms per chunk.
    assert measured["total_ms"] >= 20.0 * measured["chunk_count"]
    assert measured["total_ms"] > (
        measured["embedding_total_ms"] + measured["repository_write_ms"]
    )


async def test_total_ms_excludes_chunking_time(monkeypatch) -> None:
    """The timer starts after chunking, so slow chunking must not be charged."""
    import time

    article = snapshot()
    real_chunk_text = phase2_runner.chunk_text

    def slow_chunk_text(*args, **kwargs):
        time.sleep(0.15)
        return real_chunk_text(*args, **kwargs)

    monkeypatch.setattr(phase2_runner, "chunk_text", slow_chunk_text)
    evidence = await phase2_runner.run_phase2(
        article,
        [chunk_tuning.configuration(800, 0)],
        RecordingEmbedder(latency_ms=0.0),
        RecordingRepository(),
        context(),
    )
    measured = evidence["configurations"][0]
    assert measured["total_ms"] < 100.0
    assert measured["elapsed_ms"] >= 150.0


# --- the runtime database must survive the measurement -------------------------
#
# run_phase2 writes each candidate in turn and leaves the last one in the index.
# Run 34335579104 finished with chunk700-overlap100 holding the index, which is
# not the configuration the rest of the PoC runs under. The measurement is a
# measurement, so the standalone entry point puts the runtime baseline back
# before it reports success. The migration batch keeps doing its own restore.

# Deliberately not one of the DOPEN-01 candidates and not the historical
# chunk800-overlap0, so a hard-coded baseline cannot pass these tests.
RUNTIME_CHUNK_SIZE = 640
RUNTIME_CHUNK_OVERLAP = 64
RUNTIME_CONFIG_ID = f"chunk{RUNTIME_CHUNK_SIZE}-overlap{RUNTIME_CHUNK_OVERLAP}"


class FakeSettings:
    """Only the fields the Phase 2 entry point reads."""

    database_dsn = "postgresql://example/arbw_poc"
    chunk_size = RUNTIME_CHUNK_SIZE
    chunk_overlap = RUNTIME_CHUNK_OVERLAP
    search_limit = 5


class FailingEmbedder(RecordingEmbedder):
    """Fails once the given number of chunks have been embedded."""

    def __init__(self, fail_after: int) -> None:
        super().__init__()
        self._fail_after = fail_after

    async def embed(self, texts, input_type, request_id):
        if len(self.calls) >= self._fail_after:
            raise RuntimeError("postgresql://arbw:pw@10.0.0.2 embedding refused")
        return await super().embed(texts, input_type, request_id)


class SelectiveFailureRepository(RecordingRepository):
    """Refuses the writes whose request id ends with one of the given suffixes.

    Candidate writes are identified by their config_id and the baseline rewrite
    by ":restore", so a test can fail either one without the other.
    """

    def __init__(self, *refused_suffixes: str) -> None:
        super().__init__()
        self._refused = refused_suffixes

    def replace_article(self, *args):
        super().replace_article(*args)
        request_id = str(args[-1])
        if any(request_id.endswith(suffix) for suffix in self._refused):
            raise RuntimeError("postgresql://arbw:pw@10.0.0.2 write refused")


def candidate_suffix(index: int) -> str:
    """The request id suffix of the nth DOPEN-01 candidate for the fixture."""
    return f":{chunk_tuning.build_configurations(snapshot().raw_html)[index].config_id}"


@pytest.fixture
def phase2_runtime(monkeypatch: pytest.MonkeyPatch):
    """Binds the entry point to fakes and reports what they saw."""

    def bind(embedder=None, repository=None):
        embedder = embedder or RecordingEmbedder()
        repository = repository or RecordingRepository()
        monkeypatch.setattr(phase2_runner, "get_settings", FakeSettings)
        monkeypatch.setattr(
            phase2_runner, "load_article_snapshot", lambda _dsn, _article_id: snapshot()
        )
        monkeypatch.setattr(
            phase2_runner, "build_embedding_client", lambda _settings: embedder
        )
        monkeypatch.setattr(phase2_runner, "Repository", lambda _dsn: repository)
        return embedder, repository

    return bind


async def test_standalone_phase2_rewrites_the_runtime_baseline_before_reporting(
    phase2_runtime,
) -> None:
    _embedder, repository = phase2_runtime()
    evidence = await phase2_runner.run(None, context(), 358)

    candidates = chunk_tuning.build_configurations(snapshot().raw_html)
    # One write per candidate, then one more that puts the baseline back.
    assert len(repository.writes) == len(candidates) + 1
    assert evidence["status"] == "ok"
    assert evidence["restore_status"] == phase2_runner.RESTORE_COMPLETED


async def test_the_restored_baseline_comes_from_the_runtime_settings(
    phase2_runtime,
) -> None:
    """Not chunk800-overlap0, and not whichever candidate was measured last."""
    phase2_runtime()
    evidence = await phase2_runner.run(None, context(), 358)

    assert evidence["end_state_configuration"] == RUNTIME_CONFIG_ID
    assert evidence["end_state_configuration"] != evidence["final_configuration"]
    source = (
        Path(__file__).resolve().parents[1] / "arbw_poc" / "phase2_runner.py"
    ).read_text(encoding="utf-8")
    assert "chunk800-overlap0" not in source
    assert "configuration(settings.chunk_size, settings.chunk_overlap)" in source


async def test_the_restore_never_appears_among_the_measured_candidates(
    phase2_runtime,
) -> None:
    """The candidate comparison must read exactly as it did before."""
    phase2_runtime()
    evidence = await phase2_runner.run(None, context(), 358)

    candidates = chunk_tuning.build_configurations(snapshot().raw_html)
    assert evidence["configuration_count"] == len(candidates)
    assert len(evidence["configurations"]) == len(candidates)
    identifiers = [item["config_id"] for item in evidence["configurations"]]
    assert identifiers == [item.config_id for item in candidates]
    assert RUNTIME_CONFIG_ID not in identifiers
    # final_configuration keeps its established meaning: the last one measured.
    assert evidence["final_configuration"] == identifiers[-1]


async def test_success_evidence_says_what_the_database_was_left_holding(
    phase2_runtime,
) -> None:
    phase2_runtime()
    evidence = await phase2_runner.run(None, context(), 358)

    assert evidence["end_state_configuration"] == RUNTIME_CONFIG_ID
    assert evidence["restore_status"] == phase2_runner.RESTORE_COMPLETED
    added = set(evidence) - set(phase2_runner.EVIDENCE_FIELDS - set(phase2_runner.END_STATE_FIELDS))
    assert added == set(phase2_runner.END_STATE_FIELDS)
    restore = evidence["restore"]
    assert set(restore) == set(phase2_runner.RESTORE_FIELDS)
    assert restore["chunk_count"] >= 1
    assert restore["within_article_budget"] is True
    assert BODY_MARKER not in json.dumps(evidence, ensure_ascii=False)


async def test_a_failed_candidate_still_restores_the_baseline(phase2_runtime) -> None:
    """Earlier candidates may already have been written, so put the baseline back."""
    _embedder, repository = phase2_runtime(
        repository=SelectiveFailureRepository(candidate_suffix(-1))
    )
    with pytest.raises(Exception) as excinfo:
        await phase2_runner.run(None, context(), 358)

    stage, cause = phase2_runner.resolve_failure(excinfo.value)
    assert stage == STAGE_REPOSITORY
    assert isinstance(cause, RuntimeError)
    assert excinfo.value.restore_status == phase2_runner.RESTORE_COMPLETED
    # The last thing written is the runtime baseline, not a candidate.
    assert str(repository.writes[-1][-1]).endswith(":restore")


async def test_a_failed_restore_does_not_mask_the_candidate_failure(
    phase2_runtime,
) -> None:
    phase2_runtime(
        embedder=FailingEmbedder(fail_after=3),
        repository=SelectiveFailureRepository(":restore"),
    )
    with pytest.raises(Exception) as excinfo:
        await phase2_runner.run(None, context(), 358)

    stage, cause = phase2_runner.resolve_failure(excinfo.value)
    # Still the embedding failure that actually stopped the measurement.
    assert stage == STAGE_EMBEDDING
    assert isinstance(cause, RuntimeError)
    # ...and the cleanup outcome stays separately identifiable.
    assert excinfo.value.restore_status == phase2_runner.RESTORE_FAILED


async def test_a_restore_that_fails_on_its_own_fails_the_run(phase2_runtime) -> None:
    """A completed measurement that leaves a candidate behind is not a success."""
    phase2_runtime(repository=SelectiveFailureRepository(":restore"))
    with pytest.raises(Exception) as excinfo:
        await phase2_runner.run(None, context(), 358)

    stage, _cause = phase2_runner.resolve_failure(excinfo.value)
    assert stage == STAGE_REPOSITORY
    assert excinfo.value.restore_status == phase2_runner.RESTORE_FAILED


async def test_the_failure_report_carries_no_sensitive_text(phase2_runtime) -> None:
    phase2_runtime(embedder=FailingEmbedder(fail_after=2))
    with pytest.raises(Exception) as excinfo:
        await phase2_runner.run(None, context(), 358)

    report = phase2_runner.failure_report(excinfo.value)
    assert set(report) == {"error_type", "failure_stage", "restore_status"}
    assert report["restore_status"] in phase2_runner.RESTORE_STATUSES
    serialized = json.dumps(report, ensure_ascii=False)
    for forbidden in ("postgresql://", "10.0.0.2", "http://", BODY_MARKER):
        assert forbidden not in serialized


async def test_run_phase2_keeps_measuring_candidates_and_nothing_else() -> None:
    """The migration batch calls run_phase2 directly and does its own restore."""
    article = snapshot()
    repository = RecordingRepository()
    configurations = chunk_tuning.build_configurations(article.raw_html)
    evidence = await phase2_runner.run_phase2(
        article, configurations, RecordingEmbedder(), repository, context()
    )
    assert len(repository.writes) == len(configurations)
    assert set(evidence).isdisjoint({"end_state_configuration", "restore_status", "restore"})


def test_the_migration_batch_still_restores_the_baseline_itself() -> None:
    from arbw_poc import migration_batch

    assert "restore" in migration_batch.STEP_ORDER
    assert migration_batch.STEP_ORDER.index("phase2") < migration_batch.STEP_ORDER.index(
        "restore"
    )
    # One vocabulary for the restore outcome across both entry points.
    assert migration_batch.RESTORE_STATUSES == phase2_runner.RESTORE_STATUSES
    assert migration_batch.RESTORE_COMPLETED == phase2_runner.RESTORE_COMPLETED
    assert migration_batch.RESTORE_FAILED == phase2_runner.RESTORE_FAILED
    assert migration_batch.RESTORE_NOT_REQUIRED == phase2_runner.RESTORE_NOT_REQUIRED


async def test_verifier_accepts_the_end_state_fields(tmp_path, phase2_runtime) -> None:
    import importlib.util

    repository_root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "verify_wordpress_evidence",
        repository_root / "poc" / "scripts" / "verify_wordpress_evidence.py",
    )
    assert spec is not None and spec.loader is not None
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)

    phase2_runtime()
    evidence = await phase2_runner.run(None, context(), 358)
    assert set(evidence) == verifier.ALLOWED_PHASE2_FIELDS
    assert set(evidence["restore"]) == verifier.ALLOWED_PHASE2_RESTORE_FIELDS
    assert verifier.ALLOWED_RESTORE_STATUSES == phase2_runner.RESTORE_STATUSES

    path = tmp_path / "phase2.json"
    path.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    verified = verifier.validate_evidence(path, COMMIT, 1, False, kind="phase2")
    assert verified["end_state_configuration"] == RUNTIME_CONFIG_ID


async def test_verifier_accepts_a_failed_run_that_reports_the_restore(
    tmp_path, phase2_runtime
) -> None:
    import importlib.util

    repository_root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "verify_wordpress_evidence",
        repository_root / "poc" / "scripts" / "verify_wordpress_evidence.py",
    )
    assert spec is not None and spec.loader is not None
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)

    phase2_runtime(embedder=FailingEmbedder(fail_after=2))
    with pytest.raises(Exception) as excinfo:
        await phase2_runner.run(None, context(), 358)

    failure = {
        "run_id": "phase2-1",
        "target_git_commit": COMMIT,
        "config_id": "phase2-dopen01-comparison",
        "captured_at": None,
        "execution_command": "python -m arbw_poc.phase2_runner",
        "exit_code": 1,
        "vm_state": dict(VM_STATE),
        "status": "error",
        **phase2_runner.failure_report(excinfo.value),
    }
    path = tmp_path / "phase2.json"
    path.write_text(json.dumps(failure, ensure_ascii=False), encoding="utf-8")
    verified = verifier.validate_evidence(path, COMMIT, 1, True, kind="phase2")
    assert verified["restore_status"] in phase2_runner.RESTORE_STATUSES
    assert verified["failure_stage"] == STAGE_EMBEDDING
