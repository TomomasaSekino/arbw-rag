"""Real PostgreSQL transactional contract checks for ND-SYNC-004/009/010/012/029/031.

The CI service uses an ephemeral PostgreSQL database with trust auth; never a
production DB. The schema below models approved Data tables and constraints.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
import uuid

import psycopg
from psycopg import sql
import pytest


DSN = os.environ.get("ARBW_TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires isolated PostgreSQL CI service")
SQL_DIR = Path(__file__).resolve().parents[1] / "sql"
TYPES = {
    "sync_begin_run": "uuid, text, text",
    "sync_ensure_article": "bigint, bigint",
    "sync_acquire_article_lock": "bigint, uuid",
    "sync_heartbeat_article_lock": "bigint, uuid, uuid",
    "sync_release_article_lock": "bigint, uuid",
    "sync_classify_lock_unavailable": "uuid, bigint",
    "sync_record_lock_skip": "uuid, bigint",
    "sync_finish_run": "uuid, text, integer, integer, integer, integer, integer",
}


def execute_sql(conn, name, *params):
    """Execute the actual PostgreSQL $1 placeholders through PREPARE/EXECUTE."""
    assert name in TYPES
    query = (SQL_DIR / (name + ".sql")).read_text(encoding="utf-8")
    with conn.cursor() as cursor:
        # PostgreSQL EXECUTE is a utility command and cannot contain extended
        # protocol $N placeholders. SQL Literal quotes fixture inputs safely.
        # The actual production SQL remains parameterized with $1, $2 ...
        cursor.execute("DEALLOCATE ALL", prepare=False)
        cursor.execute("PREPARE arbw_contract(" + TYPES[name] + ") AS " + query,
                       prepare=False)
        invocation = sql.SQL("EXECUTE arbw_contract ({})").format(
            sql.SQL(", ").join(sql.Literal(value) for value in params)
        )
        cursor.execute(invocation, prepare=False)
        return cursor.fetchall()


# The shared db fixture comes from conftest.py and applies the COMPLETE
# formal WBS-DATA-01 migration rather than a synthesized partial table set.


@pytest.fixture
def clean(db):
    with db.cursor() as c:
        c.execute(
            "TRUNCATE arbw.article_lock, arbw.event_log, arbw.article_state,"
            " arbw.article, arbw.sync_run RESTART IDENTITY CASCADE"
        )
    return db


def start(conn, mode="normal", trigger="manual"):
    execution = uuid.uuid4()
    rows = execute_sql(conn, "sync_begin_run", execution, trigger, mode)
    assert rows == [(str(execution), "RUNNING")]
    return execution


def article(conn, wp_id=123):
    rows = execute_sql(conn, "sync_ensure_article", 1, wp_id)
    assert len(rows) == 1 and type(rows[0][0]) is str
    return int(rows[0][0])


def acquire(conn, article_id, run_id):
    rows = execute_sql(conn, "sync_acquire_article_lock", article_id, run_id)
    return rows


def test_run_record_created_once_and_invalid_mode_is_rejected(clean):
    run_id = start(clean)
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute_sql(clean, "sync_begin_run", run_id, "manual", "normal")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute_sql(clean, "sync_begin_run", uuid.uuid4(), "manual", "recovery")
    with clean.cursor() as c:
        c.execute("SELECT COUNT(*), COUNT(ended_at) FROM arbw.sync_run")
        assert c.fetchone() == (1, 0)


def test_article_and_state_created_atomically_idempotently(clean):
    first = article(clean, 325)
    second = article(clean, 325)
    assert first == second
    with clean.cursor() as c:
        c.execute("SELECT wp_post_id, baseline_exists FROM arbw.article")
        assert c.fetchall() == [(325, False)]
        c.execute("SELECT article_id, state_code, publication_code FROM arbw.article_state")
        assert c.fetchall() == [(first, "ST-01", "PUB-01")]


def test_article_and_state_rollback_together_on_state_insert_failure(clean):
    with clean.cursor() as c:
        c.execute("""
            CREATE OR REPLACE FUNCTION arbw.block_fixture_state_insert()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'synthetic state insert rejection';
            END
            $$
        """)
        c.execute("""
            CREATE TRIGGER reject_state_fixture
            BEFORE INSERT ON arbw.article_state
            FOR EACH ROW EXECUTE FUNCTION arbw.block_fixture_state_insert()
        """)
    try:
        with pytest.raises(psycopg.errors.RaiseException):
            execute_sql(clean, "sync_ensure_article", 1, 9999)
        with clean.cursor() as c:
            c.execute("SELECT COUNT(*) FROM arbw.article WHERE wp_post_id = 9999")
            assert c.fetchone()[0] == 0
    finally:
        with clean.cursor() as c:
            c.execute("DROP TRIGGER reject_state_fixture ON arbw.article_state")
            c.execute("DROP FUNCTION arbw.block_fixture_state_insert()")


def test_contended_lock_skips_without_changing_state_and_logs_safely(clean):
    run_a = start(clean)
    run_b = start(clean)
    item = article(clean)
    first = acquire(clean, item, run_a)
    assert len(first) == 1
    token = uuid.UUID(first[0][1])
    assert first[0][0] == str(item)
    assert acquire(clean, item, run_b) == []
    skip = execute_sql(clean, "sync_record_lock_skip", run_b, item)
    assert len(skip) == 1 and int(skip[0][0]) > 0
    with clean.cursor() as c:
        c.execute("SELECT owner_execution_id, owner_token FROM arbw.article_lock")
        assert c.fetchone() == (run_a, token)
        c.execute("SELECT state_code, publication_code FROM arbw.article_state")
        assert c.fetchone() == ("ST-01", "PUB-01")
        c.execute("SELECT event_code, result_code, safe_detail FROM arbw.event_log")
        assert c.fetchone() == ("lock_skipped", "SKIPPED", {})
    assert execute_sql(clean, "sync_release_article_lock", item, uuid.uuid4()) == []
    assert execute_sql(clean, "sync_release_article_lock", item, token) == [(str(item),)]
    assert execute_sql(clean, "sync_release_article_lock", item, token) == []
    second = acquire(clean, item, run_b)
    assert len(second) == 1 and second[0][1] != str(token)


def test_independent_postgres_connection_cannot_steal_or_release_active_owner(clean):
    owner = start(clean)
    contender = start(clean)
    item = article(clean)
    original = acquire(clean, item, owner)
    assert len(original) == 1
    with psycopg.connect(DSN, autocommit=True, prepare_threshold=None) as other:
        assert acquire(other, item, contender) == []
        assert execute_sql(other, "sync_release_article_lock", item, uuid.uuid4()) == []
        with other.cursor() as c:
            c.execute("SELECT owner_execution_id FROM arbw.article_lock WHERE article_id = %s", (item,))
            assert c.fetchone() == (owner,)


def test_heartbeat_requires_both_execution_and_owner_token(clean):
    owner = start(clean)
    stranger = start(clean)
    item = article(clean)
    token = uuid.UUID(acquire(clean, item, owner)[0][1])
    assert execute_sql(clean, "sync_heartbeat_article_lock", item, stranger, token) == []
    assert execute_sql(clean, "sync_heartbeat_article_lock", item, owner, uuid.uuid4()) == []
    assert execute_sql(clean, "sync_heartbeat_article_lock", item, owner, token) == [(str(item),)]


def test_lock_requires_existing_execution_and_article(clean):
    run_id = start(clean)
    item = article(clean)
    missing_run = uuid.uuid4()
    # New RUNNING eligibility gate rejects a nonexistent owner BEFORE insert.
    assert acquire(clean, item, missing_run) == []
    assert execute_sql(clean, "sync_classify_lock_unavailable", missing_run, item) == [
        ("run_inactive",)
    ]
    # An ACTIVE run still cannot lock a nonexistent article (FK preserved).
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        acquire(clean, item + 9000, run_id)
    with clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone()[0] == 0


def test_positive_bigint_boundaries_return_exact_text(clean):
    largest = 9223372036854775807
    item = article(clean, largest)
    with clean.cursor() as c:
        c.execute("SELECT wp_post_id FROM arbw.article")
        assert c.fetchone()[0] == largest
    first = execute_sql(clean, "sync_ensure_article", 1, largest)
    assert first == [(str(item),)]
    with pytest.raises(psycopg.errors.CheckViolation):
        execute_sql(clean, "sync_ensure_article", 1, -1)


def test_finish_run_atomic_once_guarded_result_and_counts(clean):
    run_id = start(clean)
    assert execute_sql(clean, "sync_finish_run", run_id, "SUCCESS", 4, 2, 1, 0, 1) == [
        (str(run_id), "SUCCESS")
    ]
    assert execute_sql(clean, "sync_finish_run", run_id, "FAILURE", 4, 2, 1, 1, 0) == []
    with clean.cursor() as c:
        c.execute("""
            SELECT result_code, ended_at IS NOT NULL,
                target_count, updated_count, excluded_count, error_count, skipped_count
            FROM arbw.sync_run WHERE execution_id = %s
        """, (run_id,))
        assert c.fetchone() == ("SUCCESS", True, 4, 2, 1, 0, 1)


def test_finish_run_rejects_invalid_result_and_negative_counts(clean):
    run_id = start(clean)
    assert execute_sql(clean, "sync_finish_run", run_id, "SKIPPED", 1, 0, 0, 0, 1) == []
    assert execute_sql(clean, "sync_finish_run", run_id, "SUCCESS", 1, 0, -1, 0, 0) == []
    with clean.cursor() as c:
        c.execute("SELECT result_code, ended_at FROM arbw.sync_run WHERE execution_id = %s", (run_id,))
        assert c.fetchone() == ("RUNNING", None)


def test_sql_is_parameterized_and_does_not_auto_take_over_stale_locks():
    expected = set(TYPES)
    actual = {path.stem for path in SQL_DIR.glob("sync_*.sql")} - {"sync_known_articles"}
    assert expected <= actual
    for name in TYPES:
        source = (SQL_DIR / (name + ".sql")).read_text(encoding="utf-8")
        lowered = source.lower()
        assert "$1" in source
        assert "stalled_threshold" not in lowered
        assert "password" not in lowered
    acquire_src = (SQL_DIR / "sync_acquire_article_lock.sql").read_text(encoding="utf-8")
    assert "ON CONFLICT (article_id) DO NOTHING" in acquire_src
    release_src = (SQL_DIR / "sync_release_article_lock.sql").read_text(encoding="utf-8")
    assert "owner_token = $2::uuid" in release_src


def test_terminal_owner_is_ineligible_even_if_article_is_unlocked(clean):
    """An ended run cannot acquire a lock; nonexistence is not a normal skip."""
    ended = start(clean)
    item = article(clean, 555)
    assert execute_sql(clean, "sync_finish_run", ended, "SUCCESS", 0, 0, 0, 0, 0) == [
        (str(ended), "SUCCESS")
    ]
    assert acquire(clean, item, ended) == []
    # FAILURE is terminal as well, even if it intentionally leaves locks intact.
    failed = start(clean)
    assert execute_sql(clean, "sync_finish_run", failed, "FAILURE", 0, 0, 0, 0, 0) == [
        (str(failed), "FAILURE")
    ]
    assert acquire(clean, item, failed) == []
    with clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone() == (0,)


def test_success_and_partial_failure_refuse_outstanding_owner_lock(clean):
    owner = start(clean)
    item = article(clean, 560)
    token = uuid.UUID(acquire(clean, item, owner)[0][1])
    assert execute_sql(clean, "sync_finish_run", owner, "SUCCESS", 1, 0, 0, 0, 1) == []
    assert execute_sql(clean, "sync_finish_run", owner, "PARTIAL_FAILURE", 1, 0, 0, 0, 1) == []
    with clean.cursor() as c:
        c.execute("SELECT result_code, ended_at FROM arbw.sync_run WHERE execution_id = %s", (owner,))
        assert c.fetchone() == ("RUNNING", None)
    assert execute_sql(clean, "sync_release_article_lock", item, token) == [(str(item),)]
    assert execute_sql(clean, "sync_finish_run", owner, "PARTIAL_FAILURE", 1, 0, 0, 0, 1) == [
        (str(owner), "PARTIAL_FAILURE")
    ]


def test_failure_retains_lock_for_explicit_stale_recovery(clean):
    """A failed execution is visible, but it cannot silently unlock another actor."""
    owner = start(clean)
    item = article(clean, 561)
    token = uuid.UUID(acquire(clean, item, owner)[0][1])
    assert execute_sql(clean, "sync_finish_run", owner, "FAILURE", 1, 0, 0, 1, 0) == [
        (str(owner), "FAILURE")
    ]
    with clean.cursor() as c:
        c.execute("SELECT owner_execution_id, owner_token FROM arbw.article_lock")
        assert c.fetchone() == (owner, token)
    assert acquire(clean, item, owner) == []
    assert execute_sql(clean, "sync_release_article_lock", item, uuid.uuid4()) == []
    assert execute_sql(clean, "sync_release_article_lock", item, token) == [(str(item),)]


def test_finish_waits_for_concurrent_acquire_commit_then_rejects_success(clean):
    """Finalizer's fresh snapshot must see a lock inserted while it was waiting."""
    owner = start(clean)
    item = article(clean, 562)
    with psycopg.connect(DSN, autocommit=False, prepare_threshold=None) as a:
        lock = acquire(a, item, owner)
        assert len(lock) == 1

        def finish_other():
            with psycopg.connect(DSN, autocommit=True, prepare_threshold=None) as b:
                with b.cursor() as c:
                    c.execute("SET statement_timeout TO '6000ms'")
                return execute_sql(b, "sync_finish_run", owner, "SUCCESS", 1, 0, 0, 0, 1)

        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(finish_other)
            time.sleep(0.2)
            assert not done.done(), "finish must wait for owner-row FOR SHARE"
            a.commit()
            assert done.result(timeout=8) == []
    with clean.cursor() as c:
        c.execute("SELECT result_code, ended_at FROM arbw.sync_run WHERE execution_id=%s", (owner,))
        assert c.fetchone() == ("RUNNING", None)
    assert execute_sql(clean, "sync_release_article_lock", item, uuid.UUID(lock[0][1])) == [
        (str(item),)
    ]


def test_acquire_waits_for_concurrent_finish_then_rejects_inactive_owner(clean):
    """A terminal UPDATE wins; a later acquiring run must see terminal state."""
    owner = start(clean)
    item = article(clean, 563)
    with psycopg.connect(DSN, autocommit=False, prepare_threshold=None) as a:
        with a.cursor() as c:
            c.execute("SELECT execution_id FROM arbw.sync_run WHERE execution_id=%s FOR UPDATE", (owner,))

        def acquire_other():
            with psycopg.connect(DSN, autocommit=True, prepare_threshold=None) as b:
                with b.cursor() as c:
                    c.execute("SET statement_timeout TO '6000ms'")
                return acquire(b, item, owner)

        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(acquire_other)
            time.sleep(0.2)
            assert not done.done(), "acquire must wait for the finishing run"
            with a.cursor() as c:
                c.execute(
                    "UPDATE arbw.sync_run SET result_code='SUCCESS', ended_at=CURRENT_TIMESTAMP "
                    "WHERE execution_id=%s", (owner,)
                )
            a.commit()
            assert done.result(timeout=8) == []
    with clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone() == (0,)


def test_function_is_required_dependency_not_ad_hoc_final_update():
    source = (SQL_DIR / "sync_finish_run.sql").read_text(encoding="utf-8")
    function = (SQL_DIR / "sync_install_run_finalization_guard.sql").read_text(encoding="utf-8")
    acquire_source = (SQL_DIR / "sync_acquire_article_lock.sql").read_text(encoding="utf-8")
    assert "arbw.finish_sync_run_guarded(" in source
    assert "FOR UPDATE" in function
    assert "owner_execution_id = p_execution_id" in function
    assert "p_result_code <> 'FAILURE'" in function
    assert "FOR SHARE" in acquire_source
    assert "r.result_code = 'RUNNING'" in acquire_source


def test_zero_row_lock_result_does_not_hide_inactive_run(clean):
    owner = start(clean)
    contender = start(clean)
    item = article(clean, 570)
    token = uuid.UUID(acquire(clean, item, owner)[0][1])
    assert acquire(clean, item, contender) == []
    assert execute_sql(clean, "sync_classify_lock_unavailable", contender, item) == [
        ("lock_busy",)
    ]
    assert execute_sql(clean, "sync_classify_lock_unavailable", uuid.uuid4(), item) == [
        ("run_inactive",)
    ]
    assert execute_sql(clean, "sync_release_article_lock", item, token) == [(str(item),)]
    assert execute_sql(clean, "sync_finish_run", contender, "SUCCESS", 1, 0, 0, 0, 1) == [
        (str(contender), "SUCCESS")
    ]
    assert acquire(clean, item, contender) == []
    assert execute_sql(clean, "sync_classify_lock_unavailable", contender, item) == [
        ("run_inactive",)
    ]
    assert execute_sql(clean, "sync_classify_lock_unavailable", owner, item) == [
        ("unresolved",)
    ]


def test_lock_classification_does_not_expose_owner_token(clean):
    owner = start(clean)
    contender = start(clean)
    item = article(clean, 571)
    token = acquire(clean, item, owner)[0][1]
    result = execute_sql(clean, "sync_classify_lock_unavailable", contender, item)
    assert result == [("lock_busy",)]
    assert token not in repr(result)
