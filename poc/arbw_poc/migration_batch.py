"""Ordered batch for the move from in-VM SentenceTransformers to kuro-pc Ollama.

The generation condition changes, so every vector already in pgvector is stale.
The steps therefore run as one unit in a fixed order:

    preflight -> reindex -> search -> phase2 -> restore -> final_search

Two of those orderings are safety properties rather than conveniences.

Nothing may touch the index before the preflight has resolved the model
identity. The database schema is applied earlier still, by the orchestrator, so
it only widens the revision column and deletes nothing: if the preflight fails
because kuro-pc is unreachable, the model is absent or the digest disagrees, the
existing index is still there.

The batch also may not stop at Phase 2. run_phase2 writes one candidate
configuration after another and leaves the last one in the index, which is not
the configuration the verified search ran against. The baseline is therefore
written again and searched again, so what the run leaves behind is what it
verified. If a step fails after the baseline was first written, the restore is
still attempted; a restore that fails is reported alongside the original
failure rather than in place of it.

Only counts, timings, fixed step labels and the resolved model identity leave
this module. The endpoint, the DSN, article text, query text and vectors never
reach the evidence.
"""
import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import sys
import uuid
from typing import Awaitable, Callable

from .chunk_tuning import build_configurations, configuration
from .config import get_settings
from .embedding_client import build_embedding_client
from .ingest import (
    STAGE_CONFIGURATION,
    STAGE_EMBEDDING,
    STAGE_REPOSITORY,
    STAGE_UNKNOWN,
    IngestStageError,
    resolve_failure,
)
from .phase2_runner import (
    RESTORE_COMPLETED,
    RESTORE_FAILED,
    RESTORE_NOT_REQUIRED,
    RESTORE_STATUSES,
    Phase2Context,
    load_article_snapshot,
    measure_configuration_run,
    run_phase2,
)
from .repository import Repository
from .search_smoke import SearchSmokeContext, TargetArticle, run_search_smoke
from .trace import trace_event


STEP_ORDER = (
    "preflight",
    "reindex",
    "search",
    "phase2",
    "restore",
    "final_search",
)

# The step that puts the runtime baseline back into the index, and the step
# after which the index no longer holds it.
RESTORE_STEP = "restore"
BASELINE_STEP = "reindex"

# Assembling the success evidence is part of the batch, not something that
# happens after it. A defect there says nothing about how far the run got, so it
# is reported under its own label and must not erase the completed steps or the
# state of the index. It is not in STEP_ORDER: it is not a step that can be
# skipped, retried or restored from.
EVIDENCE_STEP = "evidence"

# The labels describing what happened to the baseline index when the batch did
# not finish are defined in phase2_runner and imported above: the standalone
# Phase 2 measurement now restores the baseline too, and one vocabulary keeps the
# two evidence formats readable side by side.

# The stage each step is attributed to when it fails.
STEP_STAGES = {
    "preflight": STAGE_EMBEDDING,
    "reindex": STAGE_REPOSITORY,
    "search": "search",
    "phase2": STAGE_REPOSITORY,
    "restore": STAGE_REPOSITORY,
    "final_search": "search",
}

BASELINE_FIELDS = (
    "article_id",
    "chunk_count",
    "embedding_total_ms",
    "repository_write_ms",
    "total_ms",
    "within_article_budget",
)

SEARCH_FIELDS = ("article_id", "top_article_id", "result_count")

EVIDENCE_FIELDS = frozenset(
    {
        "run_id",
        "target_git_commit",
        "config_id",
        "captured_at",
        "execution_command",
        "exit_code",
        "vm_state",
        "status",
        "model_id",
        "model_revision",
        "dimensions",
        "steps_completed",
        "reindex",
        "search",
        "phase2",
        "restore",
        "final_search",
    }
)


@dataclass(frozen=True)
class MigrationContext:
    run_id: str
    target_git_commit: str
    execution_command: str
    vm_state: dict[str, str]


def baseline_evidence(article_id: int, measurement: dict) -> dict:
    """Narrow a measure_configuration_run result to the migration baseline block.

    measure_configuration_run reports the configuration it measured, not which
    article it measured: standalone Phase 2 records the article once, at the top
    of its own evidence, so a per-configuration article_id would be redundant
    there. The migration evidence instead carries one baseline block per write,
    which does name its article. The identifier is therefore added here rather
    than by widening a contract two callers share.
    """
    completed = {"article_id": article_id, **measurement}
    return {field: completed[field] for field in BASELINE_FIELDS}


class MigrationStepError(IngestStageError):
    """A failed step, plus what became of the baseline index.

    Subclasses IngestStageError so resolve_failure keeps reporting the original
    stage and cause: a restore that also fails must never mask why the run
    failed in the first place. The restore outcome travels beside it, as a fixed
    label, so the two are separately identifiable in the evidence.
    """

    def __init__(
        self,
        step: str,
        stage: str,
        cause: BaseException,
        steps_completed: tuple[str, ...],
        restore_status: str,
    ) -> None:
        super().__init__(stage, cause)
        self.step = step
        self.steps_completed = tuple(steps_completed)
        self.restore_status = restore_status


def failure_report(exc: BaseException) -> dict:
    """The safe failure fields: stage and step labels, never a message."""
    stage, cause = resolve_failure(exc)
    steps_completed: tuple[str, ...] = ()
    restore_status = RESTORE_NOT_REQUIRED
    if isinstance(exc, MigrationStepError):
        steps_completed = exc.steps_completed
        restore_status = exc.restore_status
    return {
        "error_type": type(cause).__name__,
        "failure_stage": stage,
        "steps_completed": list(steps_completed),
        "restore_status": restore_status,
    }


async def run_migration(
    steps: dict[str, Callable[[], Awaitable]], context: MigrationContext
) -> dict:
    """Run the steps in STEP_ORDER, stopping at the first failure.

    A failure after the baseline has been written triggers one best-effort
    restore, so the run never ends with a Phase 2 candidate left in the index.

    Building the evidence is covered too. A step result that does not carry what
    the evidence needs is a defect in this module, not in the run: the steps did
    happen, so the failure is reported with the steps that completed and the
    state the index was left in, instead of as a bare error that says neither.
    """
    completed: list[str] = []
    results: dict[str, object] = {}
    for name in STEP_ORDER:
        trace_event(context.run_id, f"migration_{name}_started")
        try:
            results[name] = await steps[name]()
        except Exception as exc:
            restore_status = await _restore_after_failure(steps, context, completed, name)
            raise MigrationStepError(
                name, STEP_STAGES[name], exc, tuple(completed), restore_status
            ) from exc
        completed.append(name)
        trace_event(context.run_id, f"migration_{name}_completed")

    try:
        return _build_evidence(context, completed, results)
    except Exception as exc:
        restore_status = await _restore_after_failure(
            steps, context, completed, EVIDENCE_STEP
        )
        raise MigrationStepError(
            EVIDENCE_STEP, STAGE_UNKNOWN, exc, tuple(completed), restore_status
        ) from exc


def _build_evidence(
    context: MigrationContext, completed: list[str], results: dict[str, object]
) -> dict:
    """The success manifest: counts, timings and the resolved model identity."""
    identity = results["preflight"]
    reindex = dict(results["reindex"])
    restore = dict(results["restore"])
    search = results["search"]
    final_search = results["final_search"]
    phase2 = results["phase2"]
    return {
        "run_id": context.run_id,
        "target_git_commit": context.target_git_commit,
        "config_id": "embedding-migration",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": context.execution_command,
        "exit_code": 0,
        "vm_state": context.vm_state,
        "status": "ok",
        "model_id": identity.model_id,
        "model_revision": identity.model_revision,
        "dimensions": identity.dimensions,
        "steps_completed": completed,
        "reindex": {field: reindex[field] for field in BASELINE_FIELDS},
        "search": {field: search[field] for field in SEARCH_FIELDS},
        "phase2": {
            field: phase2[field]
            for field in ("configuration_count", "final_configuration")
        },
        "restore": {field: restore[field] for field in BASELINE_FIELDS},
        "final_search": {field: final_search[field] for field in SEARCH_FIELDS},
    }


async def _restore_after_failure(
    steps: dict[str, Callable[[], Awaitable]],
    context: MigrationContext,
    completed: list[str],
    failed_step: str,
) -> str:
    """Put the runtime baseline back, as far as that is still possible."""
    if RESTORE_STEP in completed:
        # The baseline is already back; only the final search failed after it.
        return RESTORE_COMPLETED
    if failed_step == RESTORE_STEP:
        return RESTORE_FAILED
    if BASELINE_STEP not in completed:
        # Nothing was written under the new condition. reindex writes the article
        # in one transaction, so a failure there leaves the index as it was.
        return RESTORE_NOT_REQUIRED
    trace_event(context.run_id, "migration_restore_started")
    try:
        await steps[RESTORE_STEP]()
    except Exception:
        trace_event(context.run_id, "migration_restore_failed")
        return RESTORE_FAILED
    trace_event(context.run_id, "migration_restore_completed")
    return RESTORE_COMPLETED


def build_steps(settings, context: MigrationContext, article_id: int | None) -> dict:
    """Bind the real steps against the configured services."""
    embedder = build_embedding_client(settings)
    repository = Repository(settings.database_dsn)
    state: dict[str, object] = {}
    # The runtime chunk configuration, so the index holds the condition the rest
    # of the PoC runs under both when it is first queried and when the run ends.
    baseline = configuration(settings.chunk_size, settings.chunk_overlap)

    async def preflight():
        return await embedder.preflight()

    async def write_runtime_baseline(label: str):
        article = state["article"]
        measurement = await measure_configuration_run(
            article, baseline, embedder, repository, f"{context.run_id}:{label}"
        )
        return baseline_evidence(article.article_id, measurement)

    async def reindex():
        state["article"] = load_article_snapshot(settings.database_dsn, article_id)
        return await write_runtime_baseline("reindex")

    async def restore():
        # run_phase2 leaves the last measured candidate in the index. The
        # baseline is written again so the run ends on the configuration the
        # search verified, not on whichever candidate happened to be measured last.
        return await write_runtime_baseline("restore")

    def search_step(label: str):
        async def step():
            article = state["article"]
            return await run_search_smoke(
                TargetArticle(article_id=article.article_id, title=article.title),
                settings,
                SearchSmokeContext(
                    run_id=f"{context.run_id}:{label}",
                    target_git_commit=context.target_git_commit,
                    config_id="embedding-migration",
                    execution_command=context.execution_command,
                    vm_state=context.vm_state,
                ),
            )

        return step

    async def phase2():
        article = state["article"]
        return await run_phase2(
            article,
            build_configurations(article.raw_html),
            embedder,
            repository,
            Phase2Context(
                run_id=f"{context.run_id}:phase2",
                target_git_commit=context.target_git_commit,
                execution_command=context.execution_command,
                vm_state=context.vm_state,
            ),
        )

    return {
        "preflight": preflight,
        "reindex": reindex,
        "search": search_step("search"),
        "phase2": phase2,
        "restore": restore,
        "final_search": search_step("final-search"),
    }


async def run(
    evidence_path: Path | None, context: MigrationContext, article_id: int | None
) -> dict:
    try:
        settings = get_settings()
        if not settings.embedding_model_digest:
            raise RuntimeError("ARBW_EMBEDDING_MODEL_DIGEST is required")
    except Exception as exc:
        raise IngestStageError(STAGE_CONFIGURATION, exc) from exc

    evidence = await run_migration(build_steps(settings, context, article_id), context)
    if evidence_path:
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--vm-state", type=Path, required=True)
    parser.add_argument("--article-id", type=int, default=None)
    args = parser.parse_args()
    context = MigrationContext(
        run_id=args.run_id or str(uuid.uuid4()),
        target_git_commit=args.target_git_commit,
        execution_command=shlex.join(sys.argv),
        vm_state=json.loads(args.vm_state.read_text(encoding="utf-8")),
    )
    try:
        result = asyncio.run(run(args.evidence, context, args.article_id))
    except Exception as exc:
        failure = {
            "run_id": context.run_id,
            "target_git_commit": context.target_git_commit,
            "config_id": "embedding-migration",
            "captured_at": None,
            "execution_command": context.execution_command,
            "exit_code": 1,
            "vm_state": context.vm_state,
            "status": "error",
            **failure_report(exc),
        }
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(
            json.dumps(failure, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps({"status": "error", "run_id": context.run_id}))
        return 1
    print(json.dumps({"status": result["status"], "run_id": context.run_id}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
