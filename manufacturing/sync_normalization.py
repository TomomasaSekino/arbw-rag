"""WF-SYNC-01 IF-01 inventory contract and non-destructive sync candidates.

This module validates one-document IF-01 payloads and non-destructive
candidate classification. No network access or database writes.
A candidate is never permission to alter an article or steal its lock.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
from typing import Any
from uuid import UUID

_MAX_ID = 2**63 - 1
_IF01_KEYS = frozenset({"request_id", "complete", "item_count", "items"})
_ROW_KEYS = frozenset({"ID", "post_type", "post_status", "post_modified_gmt"})
_KNOWN_KEYS = frozenset({
    "wp_post_id", "baseline_exists", "baseline_post_type",
    "baseline_status", "baseline_modified_at", "state_code",
    "publication_code", "phase_code",
})
_WP_DATE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_STATES = frozenset({f"ST-0{i}" for i in range(1, 7)})
_PUBLICATIONS = frozenset({f"PUB-0{i}" for i in range(1, 4)})
_PHASES = frozenset({f"PH-{i}" for i in range(1, 5)})

class ListingError(ValueError):
    """Fixed-message validation error; never echoes source values or bodies."""


@dataclass(frozen=True)
class InventoryItem:
    post_id: int
    post_type: str
    status: str
    modified_gmt: str
    modified_at: datetime


@dataclass(frozen=True)
class Snapshot:
    request_id: str
    items: tuple[InventoryItem, ...]


@dataclass(frozen=True)
class SyncCandidate:
    post_id: int
    article_id: int | None
    difference_type: str
    reason: str
    requires_lock: bool
    requires_wp_recheck: bool


def _id(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= _MAX_ID:
        raise ListingError("invalid WordPress article ID")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ListingError("invalid WordPress inventory field")
    return value


def _wp_timestamp(value: Any) -> datetime:
    # Interface 04 R13: WordPress GMT timestamps have a SPACE separator.
    if not isinstance(value, str) or _WP_DATE.fullmatch(value) is None:
        raise ListingError("invalid WordPress GMT timestamp")
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError as exc:
        raise ListingError("invalid WordPress GMT timestamp") from exc


def _baseline_timestamp(value: Any) -> datetime:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
    except (ValueError, TypeError, AttributeError) as exc:
        raise ListingError("invalid committed baseline timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ListingError("committed baseline timestamp requires timezone")
    return parsed.astimezone(timezone.utc)


def _row(value: Any) -> InventoryItem:
    if not isinstance(value, dict) or set(value) != _ROW_KEYS:
        raise ListingError("invalid IF-01 inventory item fields")
    article_id = _id(value["ID"])
    kind = _text(value["post_type"])
    status = _text(value["post_status"])
    modified = value["post_modified_gmt"]
    timestamp = _wp_timestamp(modified)
    return InventoryItem(article_id, kind, status, modified, timestamp)


def _uuid(value: Any) -> str:
    if not isinstance(value, str):
        raise ListingError("invalid IF-01 request ID")
    try:
        UUID(value)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ListingError("invalid IF-01 request ID") from exc
    return value


def normalize_snapshot(document: object) -> Snapshot:
    """Parse a single complete IF-01 UTF-8 JSON document (Interface 04 R6-13).

    A failed/partial CLI query must never be represented as complete=true.
    Duplicate IDs, malformed fields or a count mismatch fail the whole run.
    """
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except (TypeError, ValueError) as exc:
            raise ListingError("invalid IF-01 JSON document") from exc
    if not isinstance(document, dict) or set(document) != _IF01_KEYS:
        raise ListingError("invalid IF-01 envelope fields")
    request_id = _uuid(document["request_id"])
    if document["complete"] is not True:
        raise ListingError("IF-01 inventory completeness not proven")
    count, rows = document["item_count"], document["items"]
    if (type(count) is not int or count < 0 or not isinstance(rows, list)
            or count != len(rows)):
        raise ListingError("IF-01 item count mismatch")
    items: dict[int, InventoryItem] = {}
    for raw in rows:
        row = _row(raw)
        if row.post_id in items:
            raise ListingError("duplicate IF-01 article ID")
        items[row.post_id] = row
    return Snapshot(request_id, tuple(items[key] for key in sorted(items)))


def _known_articles(records: object) -> dict[int, dict[str, Any]]:
    if not isinstance(records, (list, tuple)):
        raise ListingError("invalid known article collection")
    known: dict[int, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, Mapping) or not _KNOWN_KEYS <= record.keys():
            raise ListingError("invalid known article fields")
        key = _id(record["wp_post_id"])
        if key in known:
            raise ListingError("duplicate known article ID")
        exists = record["baseline_exists"]
        if type(exists) is not bool:
            raise ListingError("invalid known baseline existence")
        state, publication, phase = (
            record["state_code"], record["publication_code"], record["phase_code"]
        )
        if (not isinstance(state, str) or not isinstance(publication, str)
                or (phase is not None and not isinstance(phase, str))
                or state not in _STATES or publication not in _PUBLICATIONS
                or (phase is not None and phase not in _PHASES)):
            raise ListingError("invalid known article state")
        kind = record["baseline_post_type"]
        status = record["baseline_status"]
        modified = record["baseline_modified_at"]
        if kind is not None:
            kind = _text(kind)
        if status is not None:
            status = _text(status)
        if modified is not None:
            modified = _baseline_timestamp(modified)
        if exists and (kind is None or status is None or modified is None):
            raise ListingError("incomplete committed baseline")
        article_id = record.get("article_id")
        if article_id is not None:
            article_id = _id(article_id)
        known[key] = {
            "article_id": article_id,
            "exists": exists,
            "kind": kind,
            "status": status,
            "modified": modified,
            "state": state,
            "publication": publication,
        }
    return known


def plan_sync(
    snapshot: Snapshot, previously_known: object, *, mode: str = "normal"
) -> tuple[SyncCandidate, ...]:
    """ND-SYNC-007/013: FULL OUTER merge, stable one candidate per WP ID.

    A decision is a classification, not an automatic SQL transition.
    ND-SYNC-015/016 must transactionally suppress exclusion/deletion; lock
    ownership, ST-02 staleness and ND-SYNC-041 WP recheck belong downstream.
    """
    if not isinstance(snapshot, Snapshot):
        raise ListingError("invalid IF-01 normalized snapshot")
    if mode not in ("normal", "initial"):
        raise ListingError("invalid sync mode")
    known = _known_articles(previously_known)
    current = {row.post_id: row for row in snapshot.items}
    results = []
    for key in sorted(current.keys() | known.keys()):
        row = current.get(key)
        previous = known.get(key)
        article_id = previous["article_id"] if previous is not None else None
        same = bool(
            row is not None and previous is not None and previous["exists"]
            and row.post_type == previous["kind"]
            and row.status == previous["status"]
            and row.modified_at == previous["modified"]
        )
        confirmed_exclusion = bool(
            previous is not None and previous["state"] == "ST-06"
            and previous["publication"] == "PUB-03"
        )
        if row is None:
            if confirmed_exclusion and not previous["exists"]:
                difference, reason = "unchanged", "exclusion_already_confirmed"
            else:
                difference, reason = "complete_deleted", "missing_from_inventory"
        elif row.post_type != "post" or row.status != "publish":
            if same and confirmed_exclusion:
                difference, reason = "unchanged", "exclusion_already_confirmed"
            else:
                difference, reason = "existing_out_of_scope", (
                    "non_post_type" if row.post_type != "post" else "non_publish_status"
                )
        elif previous is None:
            difference, reason = "upsert", "new"
        elif confirmed_exclusion:
            difference, reason = "upsert", "retargeted"
        elif not previous["exists"]:
            difference, reason = "upsert", "new"
        elif not same:
            difference, reason = "upsert", "changed"
        elif previous["state"] in ("ST-04", "ST-05"):
            difference, reason = "resume_candidate", "working_snapshot_recheck_required"
        elif previous["state"] == "ST-02":
            difference, reason = "in_progress", "lock_owner_check_required"
        elif previous["state"] == "ST-03" and previous["publication"] == "PUB-02":
            difference, reason = "unchanged", "already_synced"
        else:
            difference, reason = "upsert", "work_required"

        results.append(SyncCandidate(
            post_id=key,
            article_id=article_id,
            difference_type=difference,
            reason=reason,
            requires_lock=difference != "unchanged",
            requires_wp_recheck=difference != "unchanged",
        ))
    return tuple(results)
