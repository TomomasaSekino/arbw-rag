#!/usr/bin/env python3
"""Verify WordPress real-article smoke evidence against a strict allowlist.

The smoke run may only leave non-sensitive execution metadata behind, so this
verifier rejects every field that is not explicitly permitted in addition to
checking the values of the permitted fields.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

from arbw_poc.generation import DIGEST_PATTERN, FIXED_DIMENSIONS, FIXED_MODEL_ID
from arbw_poc.sensitive_scan import scan_paths


SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
URL_PATTERN = re.compile(r"^https?://[^@\s]+$")

ALLOWED_FIELDS = frozenset(
    {
        "run_id",
        "target_git_commit",
        "config_id",
        "captured_at",
        "execution_command",
        "exit_code",
        "vm_state",
        "status",
        "article_count",
        "articles",
    }
)
# The diagnostic minimal-path smoke confirms only the
# WordPress -> chunk -> single embedding boundary, so it reports chunk counts
# and model metadata instead of article records.
ALLOWED_MINIMAL_FIELDS = frozenset(
    {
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
)
EXPECTED_EMBEDDED_CHUNKS = 1

# The Phase 1 search smoke reports retrieval metadata for one query. The query
# text itself is never recorded, only its digest.
ALLOWED_SEARCH_FIELDS = frozenset(
    {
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
)
# Phase 2 step 5 compares the DOPEN-01 candidates, so the evidence is a list of
# per-configuration counts and timings rather than a single run.
ALLOWED_PHASE2_FIELDS = frozenset(
    {
        "run_id",
        "target_git_commit",
        "config_id",
        "captured_at",
        "execution_command",
        "exit_code",
        "vm_state",
        "status",
        "article_id",
        "configuration_count",
        "configurations",
        "final_configuration",
        "article_budget_ms",
        # The measurement leaves whichever candidate it wrote last in the index,
        # so the standalone run puts the runtime baseline back. These three say
        # what the database was actually left holding; final_configuration keeps
        # meaning the last candidate that was measured.
        "end_state_configuration",
        "restore_status",
        "restore",
    }
)
ALLOWED_PHASE2_RESTORE_FIELDS = frozenset(
    {
        "chunk_count",
        "embedding_total_ms",
        "repository_write_ms",
        "total_ms",
        "within_article_budget",
    }
)
ALLOWED_PHASE2_CONFIGURATION_FIELDS = frozenset(
    {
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
)
MAX_PHASE2_CONFIGURATIONS = 6
ARTICLE_BUDGET_MS = 30_000

# Mirrors arbw_poc.phase2_runner.RESTORE_STATUSES, which the migration batch
# shares. Fixed labels, so a failed run still says whether the runtime baseline
# was put back, without carrying any exception message. Duplicated as literals
# because this verifier also runs on the Luna host, whose python3 has no project
# packages.
ALLOWED_RESTORE_STATUSES = frozenset({"not_required", "restored", "restore_failed"})

# The embedding migration runs as one ordered batch, so its evidence carries the
# resolved model identity plus a summary of each step. restore and final_search
# are what make the run's end state verifiable: Phase 2 leaves its last candidate
# in the index, so the baseline is written again and searched again afterwards.
ALLOWED_MIGRATION_FIELDS = frozenset(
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
MIGRATION_STEP_ORDER = [
    "preflight",
    "reindex",
    "search",
    "phase2",
    "restore",
    "final_search",
]
ALLOWED_MIGRATION_REINDEX_FIELDS = frozenset(
    {
        "article_id",
        "chunk_count",
        "embedding_total_ms",
        "repository_write_ms",
        "total_ms",
        "within_article_budget",
    }
)
ALLOWED_MIGRATION_SEARCH_FIELDS = frozenset(
    {"article_id", "top_article_id", "result_count"}
)
ALLOWED_MIGRATION_PHASE2_FIELDS = frozenset(
    {"configuration_count", "final_configuration"}
)
ALLOWED_FAILURE_FIELDS = frozenset(
    {
        "run_id",
        "target_git_commit",
        "config_id",
        "captured_at",
        "execution_command",
        "exit_code",
        "vm_state",
        "status",
        "error_type",
        "failure_stage",
    }
)
# A failed migration additionally records how far the batch got and what became
# of the baseline index, so a restore failure stays identifiable next to the
# original failure instead of replacing it.
ALLOWED_MIGRATION_FAILURE_FIELDS = ALLOWED_FAILURE_FIELDS | {
    "steps_completed",
    "restore_status",
}
# A failed Phase 2 measurement says the same about the runtime index, without a
# step list: the measurement is one step.
ALLOWED_PHASE2_FAILURE_FIELDS = ALLOWED_FAILURE_FIELDS | {"restore_status"}

# Mirrors arbw_poc.ingest.FAILURE_STAGES. Duplicated as literals because this
# verifier also runs on the Luna host, whose python3 has no project packages.
ALLOWED_FAILURE_STAGES = frozenset(
    {
        "configuration",
        "wordpress_fetch",
        "embedding",
        "repository",
        "search",
        "unknown",
    }
)
ALLOWED_ARTICLE_FIELDS = frozenset(
    {
        "article_id",
        "url",
        "title",
        "categories",
        "tags",
        "modified_at",
        "fetched_at",
        "body_sha256",
        "chunk_count",
        "embedding_latency_ms",
        "total_latency_ms",
        "model_id",
        "model_revision",
        "dimensions",
    }
)

# Field names in fragments so this verifier's own source stays scannable.
FORBIDDEN_FIELD_NAMES = frozenset(
    {
        "content",
        "content_" + "html",
        "raw_" + "html",
        "normalized_" + "content",
        "logical_blocks",
        "chunks",
        "embed" + "ding",
        "embed" + "dings",
        "vec" + "tor",
        "vec" + "tors",
        "que" + "ry",
        "que" + "ries",
        "pass" + "word",
        "app_" + "password",
        "to" + "ken",
        "sec" + "ret",
        "authorization",
        "auth",
        "username",
        "base_url",
        "wordpress_base_url",
    }
)
# The model revision is the Ollama manifest digest. It pins the generation
# condition inside the VM and in pgvector, and the evidence on Luna keeps it, but
# this summary is printed to stdout by both the guest and the host verification
# steps, and that stdout is the GitHub Actions step log. The summary therefore
# reports that a revision was present and validated, not which one it was.
REDACTED_SUMMARY_FIELDS = frozenset({"model_revision"})
REDACTED_SUMMARY_VALUE = "configured"


def summary_value(field: str, value: object) -> object:
    return REDACTED_SUMMARY_VALUE if field in REDACTED_SUMMARY_FIELDS else value


SUMMARY_ARTICLE_FIELDS = (
    "article_id",
    "url",
    "title",
    "categories",
    "tags",
    "modified_at",
    "fetched_at",
    "body_sha256",
    "chunk_count",
    "embedding_latency_ms",
    "total_latency_ms",
    "model_id",
    "model_revision",
    "dimensions",
)


def reject_forbidden_names(value: object, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in FORBIDDEN_FIELD_NAMES:
                raise ValueError(f"forbidden evidence field: {path}.{key}")
            reject_forbidden_names(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            reject_forbidden_names(item, f"{path}[{index}]")


def require_fields(payload: dict, allowed: frozenset, label: str) -> None:
    unexpected = sorted(payload.keys() - allowed)
    if unexpected:
        raise ValueError(f"{label}: unexpected fields: {', '.join(unexpected)}")
    missing = sorted(allowed - payload.keys())
    if missing:
        raise ValueError(f"{label}: required fields missing: {', '.join(missing)}")


def require_non_empty_text(payload: dict, field: str, label: str) -> str:
    value = payload[field]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: {field} must be a non-empty string")
    return value


def validate_captured_at(payload: dict, label: str, allow_missing: bool) -> None:
    """A successful run always timestamps its evidence.

    A failed run cannot: arbw_poc.ingest derives captured_at from the fetched
    articles and records None when no article was ingested, so the failure
    manifest is accepted with a null timestamp and nothing else.
    """
    value = payload["captured_at"]
    if value is None:
        if not allow_missing:
            raise ValueError(f"{label}: captured_at must be an ISO 8601 timestamp")
        return
    if not isinstance(value, str):
        raise ValueError(f"{label}: captured_at must be an ISO 8601 timestamp")
    datetime.fromisoformat(value)


def validate_common(payload: dict, expected_commit: str, label: str) -> None:
    if not SHA_PATTERN.fullmatch(expected_commit):
        raise ValueError("expected commit must be a full lowercase commit SHA")
    if payload["target_git_commit"] != expected_commit:
        raise ValueError(f"{label}: target_git_commit does not match the target commit")
    for field in ("run_id", "config_id", "execution_command", "status"):
        require_non_empty_text(payload, field, label)
    state = payload["vm_state"]
    if not isinstance(state, dict) or state.keys() != {"aixiac", "arbw-poc", "poc"}:
        raise ValueError(f"{label}: VM state is incomplete")
    if state["aixiac"] != "stopped" or state["poc"] != "running_unchanged":
        raise ValueError(f"{label}: ASFNPS non-interference state is not satisfied")
    if state["arbw-poc"] != "running":
        raise ValueError(f"{label}: ARBW PoC VM is not running")


def validate_identifier_list(value: object, field: str, label: str) -> None:
    if not isinstance(value, list) or any(
        not isinstance(item, int) or isinstance(item, bool) for item in value
    ):
        raise ValueError(f"{label}: {field} must be a list of taxonomy IDs")


def validate_article(article: object, label: str) -> None:
    if not isinstance(article, dict):
        raise ValueError(f"{label}: article record is not an object")
    require_fields(article, ALLOWED_ARTICLE_FIELDS, label)
    if not isinstance(article["article_id"], int) or isinstance(article["article_id"], bool):
        raise ValueError(f"{label}: article_id must be an integer")
    url = require_non_empty_text(article, "url", label)
    if not URL_PATTERN.fullmatch(url):
        raise ValueError(f"{label}: url must be a plain http(s) URL without credentials")
    require_non_empty_text(article, "title", label)
    validate_identifier_list(article["categories"], "categories", label)
    validate_identifier_list(article["tags"], "tags", label)
    datetime.fromisoformat(article["modified_at"])
    datetime.fromisoformat(article["fetched_at"])
    if not SHA256_PATTERN.fullmatch(str(article["body_sha256"])):
        raise ValueError(f"{label}: body_sha256 must be a SHA-256 digest")
    if not isinstance(article["chunk_count"], int) or article["chunk_count"] < 1:
        raise ValueError(f"{label}: chunk_count must be a positive integer")
    for field in ("embedding_latency_ms", "total_latency_ms"):
        value = article[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"{label}: {field} must be a non-negative number")
    if (
        article["model_id"] != FIXED_MODEL_ID
        or not DIGEST_PATTERN.fullmatch(str(article["model_revision"]))
        or article["dimensions"] != FIXED_DIMENSIONS
    ):
        raise ValueError(f"{label}: article does not match the fixed PoC model condition")


def validate_non_negative_number(payload: dict, field: str, label: str) -> None:
    value = payload[field]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{label}: {field} must be a non-negative number")


def validate_minimal(payload: dict, expected_commit: str, label: str) -> dict:
    require_fields(payload, ALLOWED_MINIMAL_FIELDS, label)
    validate_common(payload, expected_commit, label)
    validate_captured_at(payload, label, allow_missing=False)
    if payload["status"] != "ok":
        raise ValueError(f"{label}: unsupported status")
    if payload["exit_code"] != 0:
        raise ValueError(f"{label}: exit_code must be zero")
    if not isinstance(payload["article_id"], int) or isinstance(payload["article_id"], bool):
        raise ValueError(f"{label}: article_id must be an integer")
    if not isinstance(payload["chunk_count"], int) or payload["chunk_count"] < 1:
        raise ValueError(f"{label}: chunk_count must be a positive integer")
    if payload["embedded_chunk_count"] != EXPECTED_EMBEDDED_CHUNKS:
        raise ValueError(f"{label}: the minimal smoke must embed exactly one chunk")
    for field in ("embedding_latency_ms", "total_latency_ms"):
        validate_non_negative_number(payload, field, label)
    if (
        payload["model_id"] != FIXED_MODEL_ID
        or not DIGEST_PATTERN.fullmatch(str(payload["model_revision"]))
        or payload["embedding_dimensions"] != FIXED_DIMENSIONS
    ):
        raise ValueError(f"{label}: evidence does not match the fixed PoC model condition")
    return payload


def validate_search(payload: dict, expected_commit: str, label: str) -> dict:
    require_fields(payload, ALLOWED_SEARCH_FIELDS, label)
    validate_common(payload, expected_commit, label)
    validate_captured_at(payload, label, allow_missing=False)
    if payload["status"] != "ok":
        raise ValueError(f"{label}: unsupported status")
    if payload["exit_code"] != 0:
        raise ValueError(f"{label}: exit_code must be zero")
    for field in ("article_id", "top_article_id", "top_chunk_index"):
        if not isinstance(payload[field], int) or isinstance(payload[field], bool):
            raise ValueError(f"{label}: {field} must be an integer")
    if payload["top_article_id"] != payload["article_id"]:
        raise ValueError(f"{label}: the target article was not the top search hit")
    require_non_empty_text(payload, "query_source", label)
    if not SHA256_PATTERN.fullmatch(str(payload["query_sha256"])):
        raise ValueError(f"{label}: query_sha256 must be a SHA-256 digest")
    if payload["result_count"] < 1 or payload["result_count"] > payload["applied_limit"]:
        raise ValueError(f"{label}: result_count exceeds the applied_limit")
    if payload["applied_limit"] > payload["requested_limit"]:
        raise ValueError(f"{label}: applied_limit exceeds the requested limit")
    for field in ("source_metadata_present", "distance_absent", "request_id_present"):
        if payload[field] is not True:
            raise ValueError(f"{label}: {field} must be true")
    for field in ("embed_ms", "vector_ms", "total_ms"):
        validate_non_negative_number(payload, field, label)
    return payload


def validate_phase2(payload: dict, expected_commit: str, label: str) -> dict:
    require_fields(payload, ALLOWED_PHASE2_FIELDS, label)
    validate_common(payload, expected_commit, label)
    validate_captured_at(payload, label, allow_missing=False)
    if payload["status"] != "ok":
        raise ValueError(f"{label}: unsupported status")
    if payload["exit_code"] != 0:
        raise ValueError(f"{label}: exit_code must be zero")
    if payload["article_budget_ms"] != ARTICLE_BUDGET_MS:
        raise ValueError(f"{label}: unexpected article budget")
    measured = payload["configurations"]
    if not isinstance(measured, list) or not measured:
        raise ValueError(f"{label}: configurations must be a non-empty list")
    if len(measured) > MAX_PHASE2_CONFIGURATIONS:
        raise ValueError(
            f"{label}: PoC Plan 8.1 compares at most six configurations"
        )
    if payload["configuration_count"] != len(measured):
        raise ValueError(f"{label}: configuration_count does not match the records")
    identifiers = []
    for item in measured:
        if not isinstance(item, dict):
            raise ValueError(f"{label}: configuration record is not an object")
        require_fields(item, ALLOWED_PHASE2_CONFIGURATION_FIELDS, label)
        require_non_empty_text(item, "config_id", label)
        identifiers.append(item["config_id"])
        for field in ("chunk_size", "chunk_count", "embedding_count"):
            if not isinstance(item[field], int) or item[field] < 1:
                raise ValueError(f"{label}: {field} must be a positive integer")
        if item["chunk_overlap"] >= item["chunk_size"]:
            raise ValueError(f"{label}: chunk_overlap must be smaller than chunk_size")
        for field in (
            "embedding_total_ms",
            "repository_write_ms",
            "total_ms",
            "elapsed_ms",
            "overlap_duplicated_characters",
            "character_total",
        ):
            validate_non_negative_number(item, field, label)
        expected_budget = item["total_ms"] <= ARTICLE_BUDGET_MS
        if item["within_article_budget"] is not expected_budget:
            raise ValueError(
                f"{label}: within_article_budget disagrees with the measured total_ms"
            )
        if (
            item["model_id"] != FIXED_MODEL_ID
            or not DIGEST_PATTERN.fullmatch(str(item["model_revision"]))
            or item["dimensions"] != FIXED_DIMENSIONS
        ):
            raise ValueError(f"{label}: configuration does not match the fixed PoC model condition")
    if len(identifiers) != len(set(identifiers)):
        raise ValueError(f"{label}: configuration IDs must be unique")
    if payload["final_configuration"] not in identifiers:
        raise ValueError(f"{label}: final_configuration was not among the measured records")

    # A measurement may not redefine what the runtime index holds, so a
    # successful run ends on the runtime baseline. end_state_configuration is
    # that baseline and is not required to be one of the measured candidates.
    require_non_empty_text(payload, "end_state_configuration", label)
    status = require_non_empty_text(payload, "restore_status", label)
    if status not in ALLOWED_RESTORE_STATUSES:
        raise ValueError(f"{label}: unsupported restore_status")
    if status != "restored":
        raise ValueError(f"{label}: the runtime baseline was not restored")
    restore = payload["restore"]
    require_fields(restore, ALLOWED_PHASE2_RESTORE_FIELDS, label)
    if not isinstance(restore["chunk_count"], int) or restore["chunk_count"] < 1:
        raise ValueError(f"{label}: restore chunk_count must be a positive integer")
    for field in ("embedding_total_ms", "repository_write_ms", "total_ms"):
        validate_non_negative_number(restore, field, label)
    if restore["within_article_budget"] is not (restore["total_ms"] <= ARTICLE_BUDGET_MS):
        raise ValueError(
            f"{label}: restore within_article_budget disagrees with the measured total_ms"
        )
    return payload


def validate_migration(payload: dict, expected_commit: str, label: str) -> dict:
    require_fields(payload, ALLOWED_MIGRATION_FIELDS, label)
    validate_common(payload, expected_commit, label)
    validate_captured_at(payload, label, allow_missing=False)
    if payload["status"] != "ok":
        raise ValueError(f"{label}: unsupported status")
    if payload["exit_code"] != 0:
        raise ValueError(f"{label}: exit_code must be zero")
    # The order is the safety property: search must follow the re-index.
    if payload["steps_completed"] != MIGRATION_STEP_ORDER:
        raise ValueError(f"{label}: the migration steps did not run in the required order")
    if (
        payload["model_id"] != FIXED_MODEL_ID
        or payload["dimensions"] != FIXED_DIMENSIONS
        or not DIGEST_PATTERN.fullmatch(str(payload["model_revision"]))
    ):
        raise ValueError(f"{label}: evidence does not match the fixed PoC model condition")

    reindex = payload["reindex"]
    require_fields(reindex, ALLOWED_MIGRATION_REINDEX_FIELDS, label)
    if not isinstance(reindex["chunk_count"], int) or reindex["chunk_count"] < 1:
        raise ValueError(f"{label}: reindex chunk_count must be a positive integer")
    for field in ("embedding_total_ms", "repository_write_ms", "total_ms"):
        validate_non_negative_number(reindex, field, label)

    search = payload["search"]
    require_fields(search, ALLOWED_MIGRATION_SEARCH_FIELDS, label)
    if search["top_article_id"] != search["article_id"]:
        raise ValueError(f"{label}: the re-indexed article was not the top search hit")
    if not isinstance(search["result_count"], int) or search["result_count"] < 1:
        raise ValueError(f"{label}: search returned no result after the re-index")

    phase2 = payload["phase2"]
    require_fields(phase2, ALLOWED_MIGRATION_PHASE2_FIELDS, label)
    if not isinstance(phase2["configuration_count"], int) or phase2["configuration_count"] < 1:
        raise ValueError(f"{label}: Phase 2 measured no configuration")
    require_non_empty_text(phase2, "final_configuration", label)

    # Phase 2 leaves its last candidate in the index, so the run only ends in a
    # searchable baseline state if the restore ran and the final search passed
    # against what the restore wrote.
    restore = payload["restore"]
    require_fields(restore, ALLOWED_MIGRATION_REINDEX_FIELDS, label)
    if not isinstance(restore["chunk_count"], int) or restore["chunk_count"] < 1:
        raise ValueError(f"{label}: restore chunk_count must be a positive integer")
    for field in ("embedding_total_ms", "repository_write_ms", "total_ms"):
        validate_non_negative_number(restore, field, label)
    if restore["article_id"] != reindex["article_id"]:
        raise ValueError(f"{label}: the restore rewrote a different article")

    final_search = payload["final_search"]
    require_fields(final_search, ALLOWED_MIGRATION_SEARCH_FIELDS, label)
    if final_search["top_article_id"] != final_search["article_id"]:
        raise ValueError(
            f"{label}: the restored article was not the top search hit"
        )
    if not isinstance(final_search["result_count"], int) or final_search["result_count"] < 1:
        raise ValueError(f"{label}: the final search returned no result")
    return payload


def validate_migration_failure(payload: dict, label: str) -> None:
    """A failed migration must still say what became of the baseline index."""
    steps = payload["steps_completed"]
    if not isinstance(steps, list) or steps != MIGRATION_STEP_ORDER[: len(steps)]:
        raise ValueError(
            f"{label}: the migration steps did not run in the required order"
        )


def validate_evidence(
    path: Path,
    expected_commit: str,
    expected_articles: int,
    allow_failed_run: bool,
    kind: str = "ingest",
) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name}: evidence is not an object")
    label = path.name
    reject_forbidden_names(payload, label)
    if payload.get("status") == "error":
        if not allow_failed_run:
            raise ValueError(f"{label}: WordPress smoke reported status error")
        allowed_failure = {
            "migration": ALLOWED_MIGRATION_FAILURE_FIELDS,
            "phase2": ALLOWED_PHASE2_FAILURE_FIELDS,
        }.get(kind, ALLOWED_FAILURE_FIELDS)
        require_fields(payload, allowed_failure, label)
        validate_common(payload, expected_commit, label)
        validate_captured_at(payload, label, allow_missing=True)
        require_non_empty_text(payload, "error_type", label)
        stage = require_non_empty_text(payload, "failure_stage", label)
        if stage not in ALLOWED_FAILURE_STAGES:
            raise ValueError(f"{label}: unsupported failure_stage")
        if payload["exit_code"] == 0:
            raise ValueError(f"{label}: failed run must not report exit_code zero")
        if kind == "migration":
            validate_migration_failure(payload, label)
        if kind in ("migration", "phase2"):
            restore_status = require_non_empty_text(payload, "restore_status", label)
            if restore_status not in ALLOWED_RESTORE_STATUSES:
                raise ValueError(f"{label}: unsupported restore_status")
        return payload
    if kind == "minimal":
        return validate_minimal(payload, expected_commit, label)
    if kind == "search":
        return validate_search(payload, expected_commit, label)
    if kind == "phase2":
        return validate_phase2(payload, expected_commit, label)
    if kind == "migration":
        return validate_migration(payload, expected_commit, label)
    require_fields(payload, ALLOWED_FIELDS, label)
    validate_common(payload, expected_commit, label)
    validate_captured_at(payload, label, allow_missing=False)
    if payload["status"] != "ok":
        raise ValueError(f"{label}: unsupported status")
    if payload["exit_code"] != 0:
        raise ValueError(f"{label}: exit_code must be zero")
    articles = payload["articles"]
    if not isinstance(articles, list):
        raise ValueError(f"{label}: articles must be a list")
    if payload["article_count"] != len(articles):
        raise ValueError(f"{label}: article_count does not match the article records")
    if len(articles) != expected_articles:
        raise ValueError(
            f"{label}: expected {expected_articles} article record(s), found {len(articles)}"
        )
    for article in articles:
        validate_article(article, label)
    return payload


def print_summary(payload: dict) -> None:
    outcome = "verified" if payload["status"] == "ok" else "verified-failed-run"
    print(f"WORDPRESS_EVIDENCE={outcome}")
    for field in (
        "run_id",
        "target_git_commit",
        "config_id",
        "captured_at",
        "exit_code",
        "status",
    ):
        print(f"{field}={payload[field]}")
    state = payload["vm_state"]
    for name in ("aixiac", "arbw-poc", "poc"):
        print(f"vm_state.{name}={state[name]}")
    if "failure_stage" in payload:
        print(f"failure_stage={payload['failure_stage']}")
        print(f"error_type={payload['error_type']}")
    for field in (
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
        "chunk_count",
        "embedded_chunk_count",
        "embedding_dimensions",
        "model_id",
        "model_revision",
        "embedding_latency_ms",
        "total_latency_ms",
    ):
        if field in payload:
            print(f"{field}={summary_value(field, payload[field])}")
    for field in (
        "configuration_count",
        "final_configuration",
        "article_budget_ms",
        "end_state_configuration",
    ):
        if field in payload:
            print(f"{field}={payload[field]}")
    if "steps_completed" in payload:
        print(f"steps_completed={','.join(payload['steps_completed'])}")
    if "restore_status" in payload:
        print(f"restore_status={payload['restore_status']}")
    for section in ("reindex", "search", "phase2", "restore", "final_search"):
        block = payload.get(section)
        if isinstance(block, dict):
            for key in sorted(block):
                print(f"{section}.{key}={block[key]}")
    for index, item in enumerate(payload.get("configurations", [])):
        print(
            f"configurations[{index}]={item['config_id']} "
            f"chunks={item['chunk_count']} total_ms={item['total_ms']} "
            f"within_budget={item['within_article_budget']}"
        )
    if "article_count" not in payload:
        return
    print(f"article_count={payload.get('article_count', 0)}")
    for index, article in enumerate(payload.get("articles", [])):
        for field in SUMMARY_ARTICLE_FIELDS:
            print(f"articles[{index}].{field}={summary_value(field, article[field])}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-articles", type=int, default=1)
    parser.add_argument("--allow-failed-run", action="store_true")
    parser.add_argument(
        "--kind",
        choices=("ingest", "minimal", "search", "phase2", "migration"),
        default="ingest",
    )
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        payloads = [
            validate_evidence(
                path,
                args.expected_commit,
                args.expected_articles,
                args.allow_failed_run,
                kind=args.kind,
            )
            for path in args.paths
        ]
        roots = {path.parent.resolve() for path in args.paths}
        findings = [finding for root in roots for finding in scan_paths(root)]
        if findings:
            details = ", ".join(f"{path}:{label}" for path, label in findings)
            raise ValueError(f"sensitive evidence detected: {details}")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"WordPress evidence verification failed: {exc}", file=sys.stderr)
        return 1
    for payload in payloads:
        print_summary(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
