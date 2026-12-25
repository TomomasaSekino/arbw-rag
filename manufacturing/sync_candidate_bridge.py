"""ND-SYNC-005 -> ND-SYNC-006 -> ND-SYNC-007 candidate integration boundary.

Accept the approved IF-01 one-document inventory and the *complete* SQL
known-article snapshot produced by sql/sync_known_articles.sql. Return
read-only, non-destructive candidate decisions in deterministic ID order.

This module never executes SQL, SSH, n8n, or WordPress commands. It does
not acquire or release locks, change a publication, or infer deletion
approval from an absent WordPress inventory row.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

from .sync_normalization import ListingError, normalize_snapshot, plan_sync

_MAX_ID = (1 << 63) - 1
_INTEGER = re.compile(r"(?:0|[1-9][0-9]*)\Z")
_POSITIVE = re.compile(r"[1-9][0-9]*\Z")
_DATABASE_FIELDS = frozenset({
    "article_id",
    "wp_post_id",
    "baseline_exists",
    "baseline_post_type",
    "baseline_status",
    "baseline_modified_at",
    "state_code",
    "publication_code",
    "phase_code",
})


class CandidateBridgeError(ValueError):
    """Fixed-message failure that never interpolates raw input values."""


def _parse_decimal(value: Any, *, allow_zero: bool) -> int:
    if type(value) is int:
        number = value
    elif isinstance(value, str):
        expression = _INTEGER if allow_zero else _POSITIVE
        if expression.fullmatch(value) is None or len(value) > 19:
            raise CandidateBridgeError("invalid database decimal identifier")
        number = int(value)
    else:
        raise CandidateBridgeError("invalid database decimal identifier")
    minimum = 0 if allow_zero else 1
    if number < minimum or number > _MAX_ID:
        raise CandidateBridgeError("database identifier out of range")
    return number


def _database_snapshot(raw: Any) -> list[dict[str, Any]]:
    """Consume the ONE row returned by ND-SYNC-006 sync_known_articles.sql.

    The Postgres node may transport JSONB as an array or a JSON text string.
    Count and array length must agree; neither a missing row nor a partial
    multi-row result is silently interpreted as an empty article table.
    """
    if not isinstance(raw, dict) or set(raw) != {"known_articles", "known_item_count"}:
        raise CandidateBridgeError("invalid complete known-article snapshot")
    count = _parse_decimal(raw["known_item_count"], allow_zero=True)
    items = raw["known_articles"]
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except (ValueError, TypeError) as exc:
            raise CandidateBridgeError("invalid database article JSON") from exc
    if not isinstance(items, list) or len(items) != count:
        raise CandidateBridgeError("known-article count mismatch")

    validated: list[dict[str, Any]] = []
    ids: set[int] = set()
    internal_ids: set[int] = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != _DATABASE_FIELDS:
            raise CandidateBridgeError("invalid known-article column set")
        row = dict(item)
        row["wp_post_id"] = _parse_decimal(row["wp_post_id"], allow_zero=False)
        row["article_id"] = _parse_decimal(row["article_id"], allow_zero=False)
        if row["wp_post_id"] in ids or row["article_id"] in internal_ids:
            raise CandidateBridgeError("duplicate known-article identifier")
        if type(row["baseline_exists"]) is not bool:
            raise CandidateBridgeError("invalid committed baseline existence")
        for key in ("baseline_post_type", "baseline_status", "baseline_modified_at", "phase_code"):
            if row[key] is not None and not isinstance(row[key], str):
                raise CandidateBridgeError("invalid known-article column type")
        if not isinstance(row["state_code"], str) or not isinstance(row["publication_code"], str):
            raise CandidateBridgeError("invalid known-article state columns")
        ids.add(row["wp_post_id"])
        internal_ids.add(row["article_id"])
        validated.append(row)
    return validated


def build_candidate_batch(payload: Any) -> dict[str, Any]:
    """Join a verified IF-01 inventory to one complete arbw.article snapshot.

    Both inputs must have been obtained successfully, without a partial read
    or unapproved page slicing. n8n must stop the entire execution on
    rejection, and must verify current WP state before any suppression.
    """
    if not isinstance(payload, dict) or set(payload) != {
        "inventory", "known_snapshot", "mode"
    }:
        raise CandidateBridgeError("invalid candidate bridge envelope")
    mode = payload["mode"]
    if mode not in ("normal", "initial") or type(mode) is not str:
        raise CandidateBridgeError("invalid sync mode")
    try:
        inventory = normalize_snapshot(payload["inventory"])
        known = _database_snapshot(payload["known_snapshot"])
        candidates = plan_sync(inventory, known, mode=mode)
    except ListingError as exc:
        raise CandidateBridgeError("candidate planning contract failure") from exc

    return {
        "request_id": inventory.request_id,
        "mode": mode,
        "candidate_count": len(candidates),
        "candidates": [
            {
                # Decimal JSON strings preserve bigint precision in n8n JavaScript.
                "wp_post_id": str(row.post_id),
                "article_id": str(row.article_id) if row.article_id is not None else None,
                "difference_type": row.difference_type,
                "reason": row.reason,
                "requires_lock": row.requires_lock,
                "requires_wp_recheck": row.requires_wp_recheck,
            }
            for row in candidates
        ],
    }


def main() -> int:
    """Process exactly one JSON document from stdin, produce one safe document.

    Input data, Postgres errors, WP diagnostic details and credentials are
    never echoed. n8n should treat nonzero exit as an execution-wide failure.
    """
    try:
        request = json.load(sys.stdin)
        result = build_candidate_batch(request)
        output = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    except (CandidateBridgeError, ValueError, TypeError, UnicodeError):
        print('{"status":"failed","error_code":"candidate_contract_invalid"}', file=sys.stderr)
        return 1
    sys.stdout.write(output + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
