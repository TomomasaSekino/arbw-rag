"""WF-SYNC-01 per-article loop: executable real-PostgreSQL safety contracts.

The handler defers content modification until IF-02 live recheck exists.
Its lock must never survive the *same* SQL call even on a raised exception.
"""
from __future__ import annotations

import os
from pathlib import Path
import uuid

import psycopg
import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="requires isolated PostgreSQL + pgvector service",
)
SQL = Path(__file__).resolve().parents[1] / "sql" / "sync_install_candidate_lifecycle.sql"


@pytest.fixture
def clean(db):
    with db.cursor() as c:
        c.execute(
            "TRUNCATE arbw.article_lock, arbw.event_log, arbw.article_state, "
            "arbw.article, arbw.sync_run RESTART IDENTITY CASCADE"
        )
    return db


def begin(db):
    run = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.sync_run(execution_id, trigger_type, mode) "
            "VALUES (%s, 'manual', 'normal')", (run,)
        )
    return run


def process(db, run, wp_id, kind):
    with db.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.process_sync_candidate_lifecycle(%s,1, %s, %s)",
            (run, wp_id, kind),
        )
        return cur.fetchall()


def assert_clean_locks(db):
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone() == (0,)


def test_empty_candidate_sentinel_completes_without_created_article(clean):
    run = begin(clean)
    assert process(clean, run, None, "empty") == [(None, "EMPTY")]
    with clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article")
        assert c.fetchone() == (0,)
    assert_clean_locks(clean)


def test_unchanged_article_requires_no_write_or_lock(clean):
    run = begin(clean)
    assert process(clean, run, 123, "unchanged") == [("123", "UNCHANGED")]
    with clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article")
        assert c.fetchone() == (0,)
    assert_clean_locks(clean)


@pytest.mark.parametrize("kind", [
    "upsert", "complete_deleted", "existing_out_of_scope", "resume_candidate",
])
def test_unverified_change_is_deferred_and_lock_is_released(clean, kind):
    run = begin(clean)
    assert process(clean, run, 88, kind) == [("88", "DEFERRED")]
    with clean.cursor() as c:
        c.execute(
            "SELECT a.wp_post_id, s.state_code, s.publication_code "
            "FROM arbw.article a JOIN arbw.article_state s "
            "ON s.article_id=a.article_id"
        )
        assert c.fetchall() == [(88, "ST-01", "PUB-01")]
        c.execute("SELECT COUNT(*) FROM arbw.search_suppression")
        assert c.fetchone() == (0,)
        c.execute("SELECT COUNT(*) FROM arbw.generation")
        assert c.fetchone() == (0,)
        c.execute(
            "SELECT result_code, ended_at FROM arbw.sync_run WHERE execution_id=%s",
            (run,),
        )
        assert c.fetchone() == ("RUNNING", None)
    assert_clean_locks(clean)


def test_in_progress_does_not_try_stale_reclaim_or_mutate_state(clean):
    run = begin(clean)
    assert process(clean, run, 89, "in_progress") == [("89", "DEFERRED")]
    with clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article")
        assert c.fetchone() == (0,)
    assert_clean_locks(clean)


def test_large_wp_id_comes_back_as_exact_decimal_text(clean):
    run = begin(clean)
    big = 9007199254740997
    assert process(clean, run, big, "upsert") == [(str(big), "DEFERRED")]
    assert_clean_locks(clean)


def test_repeated_candidate_does_not_create_duplicate_article(clean):
    run = begin(clean)
    assert process(clean, run, 90, "upsert") == [("90", "DEFERRED")]
    assert process(clean, run, 90, "upsert") == [("90", "DEFERRED")]
    with clean.cursor() as c:
        c.execute("SELECT count(*) FROM arbw.article WHERE wp_post_id=90")
        assert c.fetchone() == (1,)
    assert_clean_locks(clean)


def test_other_owner_lock_is_preserved_and_only_safe_skip_is_logged(clean):
    other = begin(clean)
    run = begin(clean)
    with clean.cursor() as c:
        c.execute("INSERT INTO arbw.article(account_id,wp_post_id) VALUES(1,91) RETURNING article_id")
        article = c.fetchone()[0]
        c.execute("INSERT INTO arbw.article_state(article_id) VALUES(%s)", (article,))
        token = uuid.uuid4()
        c.execute(
            "INSERT INTO arbw.article_lock(article_id,owner_execution_id,owner_token) "
            "VALUES (%s,%s,%s)", (article, other, token)
        )
    assert process(clean, run, 91, "upsert") == [("91", "SKIPPED")]
    with clean.cursor() as c:
        c.execute("SELECT owner_execution_id, owner_token FROM arbw.article_lock")
        assert c.fetchone() == (other, token)
        c.execute(
            "SELECT execution_id, article_id, event_code, result_code, safe_detail "
            "FROM arbw.event_log"
        )
        assert c.fetchone() == (run, article, "lock_skipped", "SKIPPED", {})


def test_inactive_or_unknown_run_fails_without_creating_article(clean):
    run = begin(clean)
    with clean.cursor() as c:
        c.execute(
            "UPDATE arbw.sync_run SET result_code='SUCCESS',ended_at=CURRENT_TIMESTAMP "
            "WHERE execution_id=%s", (run,)
        )
    for owner in (run, uuid.uuid4()):
        with pytest.raises(psycopg.errors.RaiseException) as exc:
            process(clean, owner, 92, "upsert")
        assert "ARBW_SYNC_CANDIDATE_FAILED" in str(exc.value)
    with clean.cursor() as c:
        c.execute("SELECT count(*) FROM arbw.article")
        assert c.fetchone() == (0,)
    assert_clean_locks(clean)


@pytest.mark.parametrize("bad_id,kind", [
    (0, "upsert"), (-1, "upsert"), (None, "upsert"),
    (93, "unknown"), (93, "empty"), (None, "unchanged"),
])
def test_malformed_candidate_is_fail_closed_and_never_locks(clean, bad_id, kind):
    run = begin(clean)
    with pytest.raises(psycopg.errors.RaiseException):
        process(clean, run, bad_id, kind)
    assert_clean_locks(clean)


def test_release_exception_rolls_back_lock_and_article_in_same_statement(clean):
    run = begin(clean)
    with clean.cursor() as c:
        c.execute("""
            CREATE FUNCTION arbw.fixture_fail_lock_delete()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'synthetic pre-delete failure';
            END;
            $$
        """)
        c.execute("""
            CREATE TRIGGER fixture_fail_lock_delete
            BEFORE DELETE ON arbw.article_lock
            FOR EACH ROW EXECUTE FUNCTION arbw.fixture_fail_lock_delete()
        """)
    try:
        with pytest.raises(psycopg.errors.RaiseException) as exc:
            process(clean, run, 94, "upsert")
        assert "ARBW_SYNC_CANDIDATE_FAILED" in str(exc.value)
        assert "synthetic pre-delete failure" not in str(exc.value)
        with clean.cursor() as c:
            c.execute("SELECT COUNT(*) FROM arbw.article WHERE wp_post_id=94")
            assert c.fetchone() == (0,)
        assert_clean_locks(clean)
    finally:
        with clean.cursor() as c:
            c.execute("DROP TRIGGER fixture_fail_lock_delete ON arbw.article_lock")
            c.execute("DROP FUNCTION arbw.fixture_fail_lock_delete()")


def test_db_sync_can_execute_but_db_search_cannot(clean):
    run = begin(clean)
    with clean.cursor() as c:
        c.execute("SET ROLE db_sync")
        try:
            c.execute(
                "SELECT * FROM arbw.process_sync_candidate_lifecycle(%s,1,%s,'upsert')",
                (run, 95),
            )
            assert c.fetchall() == [("95", "DEFERRED")]
        finally:
            c.execute("RESET ROLE")
        c.execute("SET ROLE db_search")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(
                    "SELECT * FROM arbw.process_sync_candidate_lifecycle(%s,1,%s,'upsert')",
                    (run, 96),
                )
        finally:
            c.execute("RESET ROLE")
    assert_clean_locks(clean)


def test_function_is_invoker_not_definer_and_never_publishes(clean):
    source = SQL.read_text(encoding="utf-8")
    assert "SECURITY INVOKER" in source
    assert "REVOKE ALL ON FUNCTION" in source
    assert "TO db_sync" in source
    assert "IF p_difference_type = 'in_progress'" in source
    assert "DELETE FROM arbw.article_lock" in source
    assert "EXCEPTION WHEN OTHERS" in source
    for term in ("UPDATE arbw.article_state SET", "INSERT INTO arbw.search_suppression",
                 "UPDATE arbw.generation SET", "DELETE FROM arbw.generation"):
        assert term not in source
