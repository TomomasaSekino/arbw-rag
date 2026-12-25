"""Contract tests for ND-SYNC-006 SQL read model -> ND-SYNC-007 candidate bridge."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

from manufacturing.sync_candidate_bridge import CandidateBridgeError, build_candidate_batch


ROOT = Path(__file__).resolve().parents[2]
SQL_PATH = ROOT / "manufacturing" / "sql" / "sync_known_articles.sql"
REQ = "11111111-1111-4111-8111-111111111111"
WP_TIME = "2026-10-20 00:00:00"
BASELINE = "2026-10-20T00:00:00+00:00"


def wp(post_id=12, *, kind="post", status="publish", modified=WP_TIME):
    return {
        "ID": post_id,
        "post_type": kind,
        "post_status": status,
        "post_modified_gmt": modified,
    }


def inventory(*items, **extra):
    return {
        "request_id": REQ,
        "complete": True,
        "item_count": len(items),
        "items": list(items),
        **extra,
    }


def known(post_id=12, *, article_id=8, exists=True,
          kind="post", status="publish", modified=BASELINE,
          state="ST-03", publication="PUB-02", phase=None):
    return {
        "article_id": str(article_id),
        "wp_post_id": str(post_id),
        "baseline_exists": exists,
        "baseline_post_type": kind if exists else None,
        "baseline_status": status if exists else None,
        "baseline_modified_at": modified if exists else None,
        "state_code": state,
        "publication_code": publication,
        "phase_code": phase,
    }


def payload(*posts, previous=(), mode="normal", count=None):
    records = list(previous)
    return {
        "inventory": inventory(*posts),
        "known_snapshot": {
            "known_articles": records,
            "known_item_count": str(len(records) if count is None else count),
        },
        "mode": mode,
    }


def planned(value):
    return build_candidate_batch(value)["candidates"]


def actions(value):
    return [(x["wp_post_id"], x["difference_type"], x["reason"]) for x in planned(value)]


def test_full_outer_reads_known_published_excluded_failed_and_missing():
    base = payload(
        wp(1), wp(2, kind="page"), wp(3, modified="2026-10-20 00:00:01"),
        previous=[
            known(2, article_id=102, kind="page", state="ST-06", publication="PUB-03"),
            known(3, article_id=103),
            known(4, article_id=104),
            known(5, article_id=105, exists=False, state="ST-06", publication="PUB-03"),
            known(6, article_id=106, state="ST-04", phase="PH-2"),
        ],
    )
    assert actions(base) == [
        ("1", "upsert", "new"),
        ("2", "unchanged", "exclusion_already_confirmed"),
        ("3", "upsert", "changed"),
        ("4", "complete_deleted", "missing_from_inventory"),
        ("5", "unchanged", "exclusion_already_confirmed"),
        ("6", "complete_deleted", "missing_from_inventory"),
    ]
    result = build_candidate_batch(base)
    assert result["request_id"] == REQ
    assert result["mode"] == "normal"
    assert result["candidate_count"] == 6
    assert result["candidates"][3]["article_id"] == "104"
    assert result["candidates"][3]["requires_wp_recheck"] is True
    assert result["candidates"][4]["requires_lock"] is False


def test_empty_database_and_empty_wordpress_are_both_explicitly_complete():
    result = build_candidate_batch(payload())
    assert result == {
        "request_id": REQ, "mode": "normal", "candidate_count": 0, "candidates": []
    }


def test_failed_article_resumes_only_as_candidate_and_lock_owner_is_external():
    result = planned(payload(
        wp(12),
        previous=[known(state="ST-04", phase="PH-2")],
    ))[0]
    assert (result["difference_type"], result["reason"]) == (
        "resume_candidate", "working_snapshot_recheck_required"
    )
    assert result["requires_lock"] is True
    assert result["requires_wp_recheck"] is True
    locked = planned(payload(
        wp(12), previous=[known(state="ST-02", phase="PH-2")]
    ))[0]
    assert (locked["difference_type"], locked["reason"]) == (
        "in_progress", "lock_owner_check_required"
    )


def test_initial_mode_does_not_reprocess_unchanged_confirmed_articles():
    snapshot = payload(
        wp(12), previous=[known()], mode="initial"
    )
    result = build_candidate_batch(snapshot)
    assert result["mode"] == "initial"
    assert result["candidates"][0]["difference_type"] == "unchanged"


def test_jsonb_as_text_is_supported_but_no_partial_count_allowed():
    source = payload(wp(12), previous=[known()])
    source["known_snapshot"]["known_articles"] = json.dumps(
        source["known_snapshot"]["known_articles"]
    )
    assert actions(source) == [("12", "unchanged", "already_synced")]


def test_bigint_ids_above_javascript_max_safe_integer_remain_exact_decimal_strings():
    article_id, post_id = 9007199254740993, 9007199254740995
    request = payload(
        wp(post_id), previous=[known(post_id, article_id=article_id)]
    )
    result = planned(request)[0]
    assert result["wp_post_id"] == str(post_id)
    assert result["article_id"] == str(article_id)
    assert isinstance(result["wp_post_id"], str)
    assert result["difference_type"] == "unchanged"


def test_cli_reads_exactly_one_document_and_never_echoes_sensitive_payload():
    request = payload(wp(12), previous=[known()])
    done = subprocess.run(
        [sys.executable, "-m", "manufacturing.sync_candidate_bridge"],
        input=json.dumps(request), text=True, capture_output=True,
        cwd=ROOT, timeout=10, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    assert done.stdout.count("\n") == 1
    result = json.loads(done.stdout)
    assert result["candidate_count"] == 1
    assert result["candidates"][0]["difference_type"] == "unchanged"


@pytest.mark.parametrize("broken", [
    lambda v: v.update({"unexpected": "private-fixture-string"}),
    lambda v: v.pop("mode"),
    lambda v: v.update({"mode": "recovery"}),
    lambda v: v.update({"mode": None}),
    lambda v: v["inventory"].update({"complete": False}),
    lambda v: v["inventory"].update({"item_count": 7}),
    lambda v: v["inventory"]["items"].append(wp(12)),
    lambda v: v["known_snapshot"].update({"known_item_count": "2"}),
    lambda v: v["known_snapshot"].update({"known_item_count": True}),
    lambda v: v["known_snapshot"].update({"known_item_count": "01"}),
    lambda v: v["known_snapshot"].update({"known_articles": []}),
    lambda v: v["known_snapshot"].update({"unknown": "private-fixture-string"}),
    lambda v: v["known_snapshot"].update({"known_articles": "not-json"}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"wp_post_id": "0"}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"wp_post_id": "012"}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"wp_post_id": 12.0}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"article_id": False}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"state_code": []}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"phase_code": {}}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"publication_code": None}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"baseline_exists": "true"}),
    lambda v: v["known_snapshot"]["known_articles"][0].update({"baseline_modified_at": "not-date"}),
    lambda v: v["known_snapshot"]["known_articles"][0].pop("state_code"),
])
def test_invalid_or_partial_input_fails_closed(broken):
    data = payload(wp(12), previous=[known()])
    broken(data)
    with pytest.raises(CandidateBridgeError):
        build_candidate_batch(data)


def test_duplicate_wordpress_or_internal_database_ids_are_rejected():
    data = payload(wp(12), previous=[known(), known(post_id=13, article_id=9)])
    data["known_snapshot"]["known_articles"][1]["wp_post_id"] = "12"
    with pytest.raises(CandidateBridgeError):
        build_candidate_batch(data)
    data = payload(wp(12), previous=[known(), known(post_id=13, article_id=8)])
    with pytest.raises(CandidateBridgeError, match="duplicate"):
        build_candidate_batch(data)


def test_missing_article_state_remains_visible_then_fails_closed():
    data = payload(wp(12), previous=[known()])
    data["known_snapshot"]["known_articles"][0]["state_code"] = None
    with pytest.raises(CandidateBridgeError):
        build_candidate_batch(data)


def test_cli_error_has_fixed_safe_label_only_not_source_text():
    payload_with_marker = payload(wp(12), previous=[known()])
    payload_with_marker["known_snapshot"]["known_item_count"] = "bad-secret-marker"
    done = subprocess.run(
        [sys.executable, "-m", "manufacturing.sync_candidate_bridge"],
        input=json.dumps(payload_with_marker), text=True, capture_output=True,
        cwd=ROOT, timeout=10, check=False,
    )
    assert done.returncode == 1
    assert done.stdout == ""
    assert json.loads(done.stderr) == {
        "status": "failed", "error_code": "candidate_contract_invalid"
    }
    assert "bad-secret-marker" not in done.stderr


def test_sql_has_full_table_scope_and_one_row_even_for_empty_article_table():
    sql = SQL_PATH.read_text(encoding="utf-8")
    executable = re.sub(r"--[^\n]*", "", sql).lower()
    assert "from arbw.article as a" in executable
    assert "left join arbw.article_state as s" in executable
    assert "count(a.article_id)::text as known_item_count" in executable
    assert "jsonb_agg" in executable
    assert "'[]'::jsonb" in executable
    assert "order by a.wp_post_id" in executable
    assert "baseline_exists" in executable
    assert "baseline_modified_at" in executable
    assert "state_code" in executable
    assert "publication_code" in executable
    assert "phase_code" in executable
    assert "limit " not in executable
    assert "state_code in (" not in executable
    assert re.search(r"\b(insert|update|delete|truncate|drop|alter|grant)\b", executable) is None


def test_identical_inventory_and_known_article_order_are_deterministic():
    first = payload(
        wp(13), wp(12), wp(11, status="trash"),
        previous=[known(12, article_id=2), known(11, article_id=1)]
    )
    second = copy.deepcopy(first)
    second["inventory"]["items"].reverse()
    second["known_snapshot"]["known_articles"].reverse()
    assert build_candidate_batch(first) == build_candidate_batch(second)


def test_cli_rejects_malformed_json_without_echoing_raw_input():
    proc = subprocess.run(
        [sys.executable, "-m", "manufacturing.sync_candidate_bridge"],
        input='{"inventory":"some-user-private-string"',
        text=True, capture_output=True, cwd=ROOT, timeout=10,
        check=False,
    )
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert "some-user-private-string" not in proc.stderr
