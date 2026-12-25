"""Offline regression tests grounded in Interface 03/04 and Workflow 03."""

import json
import pytest

from manufacturing.sync_normalization import (
    ListingError,
    normalize_snapshot,
    plan_sync,
)


REQUEST_ID = "11111111-1111-4111-8111-111111111111"
WP_TIME = "2026-10-20 00:00:00"
BASELINE = "2026-10-20T00:00:00+00:00"


def wp(post_id=12, *, kind="post", status="publish", modified=WP_TIME):
    return {
        "ID": post_id,
        "post_type": kind,
        "post_status": status,
        "post_modified_gmt": modified,
    }


def inventory(*rows, complete=True, count=None):
    return {
        "request_id": REQUEST_ID,
        "complete": complete,
        "item_count": len(rows) if count is None else count,
        "items": list(rows),
    }


def known(
    post_id=12, *, exists=True, kind="post", status="publish",
    modified=BASELINE, state="ST-03", publication="PUB-02", phase=None,
    article_id=42,
):
    return {
        "wp_post_id": post_id,
        "article_id": article_id,
        "baseline_exists": exists,
        "baseline_post_type": kind if exists else None,
        "baseline_status": status if exists else None,
        "baseline_modified_at": modified if exists else None,
        "state_code": state,
        "publication_code": publication,
        "phase_code": phase,
    }


def decisions(rows, known_rows=(), *, mode="normal"):
    return plan_sync(normalize_snapshot(rows), list(known_rows), mode=mode)


def chosen(rows, known_rows=(), *, mode="normal"):
    return {
        x.post_id: (x.difference_type, x.reason)
        for x in decisions(rows, known_rows, mode=mode)
    }


def test_if01_is_single_document_with_exact_fields():
    value = inventory(wp())
    snapshot = normalize_snapshot(value)
    assert snapshot.request_id == REQUEST_ID
    assert [(x.post_id, x.post_type, x.status, x.modified_gmt) for x in snapshot.items] == [
        (12, "post", "publish", WP_TIME)
    ]
    assert snapshot == normalize_snapshot(json.dumps(value))


@pytest.mark.parametrize("bad", [
    inventory(wp(), complete=False),
    inventory(wp(), count=2),
    {**inventory(wp()), "content_" + "html": "fixture-not-a-real-body"},
    {**inventory(wp()), "item_count": True},
    {**inventory(wp()), "complete": 1},
    {**inventory(wp()), "request_id": "not-a-uuid"},
    inventory(wp(), wp()),
    inventory(wp("12")),
    inventory(wp(True)),
    inventory(wp(0)),
    inventory(wp(2**63)),
    inventory(wp(modified="2026-10-20T00:00:00")),
    inventory(wp(modified="2026-10-20 00:00:00+00:00")),
    inventory(wp(modified="2026-02-30 00:00:00")),
    inventory({**wp(), ("post_" + "content"): "fixture-not-a-real-body"}),
    inventory({k: v for k, v in wp().items() if k != "post_type"}),
])
def test_invalid_if01_fails_closed(bad):
    with pytest.raises(ListingError):
        normalize_snapshot(bad)


def test_invalid_json_document_is_not_partial_success():
    for raw in ('{"request_id":', '[]', "null", "false"):
        with pytest.raises(ListingError):
            normalize_snapshot(raw)


def test_post_type_page_publish_is_out_of_scope_not_upsert():
    assert chosen(inventory(wp(kind="page", status="publish")))[12] == (
        "existing_out_of_scope", "non_post_type"
    )


@pytest.mark.parametrize("status", ["draft", "private", "pending", "future", "trash"])
def test_post_with_non_publish_status_is_out_of_scope(status):
    assert chosen(inventory(wp(status=status)))[12] == (
        "existing_out_of_scope", "non_publish_status"
    )


def test_post_publish_new_and_changed_and_unchanged_baseline():
    assert chosen(inventory(wp()))[12] == ("upsert", "new")
    assert chosen(inventory(wp()), [known()])[12] == ("unchanged", "already_synced")
    later = wp(modified="2026-10-20 00:01:00")
    assert chosen(inventory(later), [known()])[12] == ("upsert", "changed")


def test_baseline_timestamp_is_timezone_normalized():
    baseline = known(modified="2026-10-20T09:00:00+09:00")
    assert chosen(inventory(wp()), [baseline])[12] == (
        "unchanged", "already_synced"
    )


def test_retargeting_previously_excluded_post_keeps_work_separate():
    baseline = known(state="ST-06", publication="PUB-03")
    result = decisions(inventory(wp()), [baseline])
    assert (result[0].difference_type, result[0].reason) == ("upsert", "retargeted")
    assert result[0].requires_lock and result[0].requires_wp_recheck


def test_confirmed_exclusions_do_not_repeat_work_in_initial_mode():
    excluded = known(kind="page", state="ST-06", publication="PUB-03")
    assert chosen(inventory(wp(kind="page")), [excluded], mode="initial")[12] == (
        "unchanged", "exclusion_already_confirmed"
    )
    gone = known(exists=False, state="ST-06", publication="PUB-03")
    assert chosen(inventory(), [gone], mode="initial")[12] == (
        "unchanged", "exclusion_already_confirmed"
    )


def test_missing_known_is_complete_delete_candidate_not_direct_delete():
    result = decisions(inventory(), [known()])
    assert (result[0].difference_type, result[0].reason) == (
        "complete_deleted", "missing_from_inventory"
    )
    assert result[0].requires_lock and result[0].requires_wp_recheck


@pytest.mark.parametrize("state", ["ST-04", "ST-05"])
def test_resume_only_when_wp_snapshot_matches_committed_baseline(state):
    old = known(state=state, phase="PH-2")
    assert chosen(inventory(wp()), [old])[12][0] == "resume_candidate"
    changed = wp(modified="2026-10-20 00:00:01")
    assert chosen(inventory(changed), [old])[12] == ("upsert", "changed")


def test_in_progress_does_not_grant_stale_lock_takeover():
    result = decisions(inventory(wp()), [known(state="ST-02", phase="PH-2")])
    assert result[0].difference_type == "in_progress"
    assert result[0].reason == "lock_owner_check_required"
    assert result[0].requires_wp_recheck


def test_one_candidate_per_id_full_outer_join_sorted():
    rows = inventory(
        wp(9, modified="2026-10-20 00:00:01"),
        wp(1),
        wp(7, kind="page"),
        wp(2),
    )
    existing = [
        known(9), known(10), known(2, state="ST-04"),
        known(7), known(3, state="ST-06", publication="PUB-03", exists=False),
    ]
    first = decisions(rows, existing)
    second = decisions(inventory(*list(reversed(rows["items"]))), list(reversed(existing)))
    assert first == second
    assert [item.post_id for item in first] == [1, 2, 3, 7, 9, 10]
    assert [(x.post_id, x.difference_type) for x in first] == [
        (1, "upsert"), (2, "resume_candidate"), (3, "unchanged"),
        (7, "existing_out_of_scope"), (9, "upsert"), (10, "complete_deleted"),
    ]


def test_existing_nonbaseline_article_counts_as_new_if_eligible():
    assert chosen(inventory(wp()), [known(exists=False, state="ST-01", publication="PUB-01")])[12] == (
        "upsert", "new"
    )


@pytest.mark.parametrize("broken", [
    [known(), known()],
    [{**known(), "wp_post_id": True}],
    [{**known(), "baseline_exists": "yes"}],
    [{**known(), "state_code": "ST-99"}],
    [{**known(), "baseline_modified_at": "2026-10-20 00:00:00"}],
    [{**known(), "baseline_modified_at": None}],
])
def test_duplicate_or_invalid_known_baseline_is_rejected(broken):
    with pytest.raises(ListingError):
        decisions(inventory(wp()), broken)


def test_invalid_mode_is_rejected_not_silently_treated_as_normal():
    with pytest.raises(ListingError):
        decisions(inventory(wp()), mode="recovery")


def test_exception_message_never_contains_article_content():
    sensitive = "synthetic-confidential-body-marker"
    with pytest.raises(ListingError) as err:
        normalize_snapshot(inventory({**wp(), ("post_" + "content"): sensitive}))
    assert sensitive not in str(err.value)


def test_only_unchanged_candidates_do_not_require_article_lock():
    result = decisions(inventory(wp()), [known()])
    assert result[0].difference_type == "unchanged"
    assert result[0].requires_lock is False
    assert result[0].requires_wp_recheck is False
