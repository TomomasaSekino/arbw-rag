"""WBS-DATA-01 formal migration tests on a disposable pgvector PostgreSQL DB.

The default test fixture dimension (3) is never a production adoption.
DB tests skip only without ARBW_TEST_POSTGRES_DSN; CI sets it explicitly.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import subprocess
import sys
import uuid

import psycopg
import pytest

from manufacturing.migrations.render_initial_schema import (
    MigrationInputError, render,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "manufacturing" / "migrations"
DATA_TABLES = {
    "account", "article", "article_state", "search_suppression", "generation",
    "generation_metadata", "generation_work", "chunk",
    "embedding_condition", "chunk_embedding", "sync_run", "event_log",
    "article_lock", "article_keyword",
}


@pytest.mark.parametrize("bad", [
    "", "0", "-1", "03", "2001", "99999", "3.0", "3;DROP SCHEMA arbw",
    " 3", "3 ", "NaN", "true", "3\nCREATE TABLE leak()",
])
def test_renderer_never_guesses_dimensions_or_accepts_sql_injection(bad):
    with pytest.raises(MigrationInputError):
        render(bad)


def test_renderer_is_deterministic_but_dimension_sensitive():
    one = render("3")
    assert one == render("3")
    other = render("4")
    assert one != other
    assert "public.vector(3)" in one
    assert "dimensions = 3" in one
    assert "public.vector(4)" in other
    assert "__EMBEDDING_DIMENSION__" not in one
    assert "__RUN_FINALIZATION_GUARD_SQL__" not in one
    assert "__MIGRATION_SOURCE_SHA256__" not in one
    assert one.startswith("-- WBS-DATA-01")
    assert "BEGIN;" in one and one.rstrip().endswith("COMMIT;")


def test_render_cli_requires_dimension_and_never_applies_sql(tmp_path):
    output = tmp_path / "migration.sql"
    cli = MIGRATIONS / "render_initial_schema.py"
    missing = subprocess.run(
        [sys.executable, str(cli), "--output", str(output)],
        capture_output=True, text=True, check=False, timeout=10,
    )
    assert missing.returncode != 0
    assert not output.exists()
    valid = subprocess.run(
        [sys.executable, str(cli), "--embedding-dimension", "3",
         "--output", str(output)],
        capture_output=True, text=True, check=False, timeout=10,
    )
    assert valid.returncode == 0
    assert output.read_text(encoding="utf-8") == render("3")
    assert not re.search(r"psycopg\.connect|subprocess\.run\(.*psql", cli.read_text())


@pytest.fixture
def blank(db):
    """Reset business tables, keeping migration journal intact."""
    with db.cursor() as cur:
        cur.execute(
            "TRUNCATE arbw.article_lock, arbw.event_log, arbw.article_state, "
            "arbw.article, arbw.sync_run, arbw.embedding_condition "
            "RESTART IDENTITY CASCADE"
        )
    return db


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_exactly_14_business_tables_plus_separate_migration_journal(db):
    with db.cursor() as cur:
        cur.execute("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema='arbw' AND table_type='BASE TABLE'
        """)
        tables = {row[0] for row in cur.fetchall()}
    assert tables == DATA_TABLES | {"schema_migration"}


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_schema_migration_hash_and_identity_is_recorded(db):
    with db.cursor() as cur:
        cur.execute("SELECT migration_id, source_sha256 FROM arbw.schema_migration "
                    "WHERE migration_id='0001_initial_schema'")
        recorded = cur.fetchall()
    assert len(recorded) == 1
    assert recorded[0][0] == "0001_initial_schema"
    source = render("3")
    expected = re.search(r"'0001_initial_schema', '([a-f0-9]{64})'", source).group(1)
    assert recorded[0][1].strip() == expected


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_all_business_key_constraints_and_indexes_exist(db):
    with db.cursor() as cur:
        cur.execute("""
            SELECT indexname, indexdef FROM pg_indexes
            WHERE schemaname='arbw'
        """)
        indexes = {name: definition for name, definition in cur.fetchall()}
        cur.execute("""
            SELECT conname, condeferrable, condeferred
            FROM pg_constraint WHERE connamespace='arbw'::regnamespace
        """)
        constraints = {name: (defer, deferred)
                       for name, defer, deferred in cur.fetchall()}
    assert {"uq_generation_open", "uq_one_active_condition",
            "ix_chunk_embedding_hnsw_cosine", "ix_event_by_run",
            "ix_event_by_request", "ix_event_by_article",
            "ix_article_state_candidates", "ix_generation_cleanup",
            "ix_chunk_join"} <= set(indexes)
    assert "USING hnsw" in indexes["ix_chunk_embedding_hnsw_cosine"]
    assert "vector_cosine_ops" in indexes["ix_chunk_embedding_hnsw_cosine"]
    assert constraints["fk_article_current_generation"] == (True, False)


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_vector_dimension_is_enforced_in_type_and_condition(blank):
    with blank.cursor() as cur:
        cur.execute("""
            SELECT a.atttypmod FROM pg_attribute a
            WHERE a.attrelid='arbw.chunk_embedding'::regclass
              AND a.attname='embedding'
        """)
        assert cur.fetchone() == (3,)
        with pytest.raises(psycopg.errors.CheckViolation):
            cur.execute("""
                INSERT INTO arbw.embedding_condition
                    (provider_code, model_id, model_revision, dimensions)
                VALUES ('synthetic', 'synthetic', 'synthetic', 4)
            """)
        cur.execute("""
            INSERT INTO arbw.embedding_condition
                (provider_code, model_id, model_revision, dimensions)
            VALUES ('synthetic', 'synthetic', 'synthetic', 3)
            RETURNING condition_id
        """)
        # PostgreSQL sequences are not transactional: the failed insert above
        # consumed a value, so only require a successful positive identity.
        assert cur.fetchone()[0] > 0


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_one_active_condition_and_one_open_generation_are_enforced(blank):
    with blank.cursor() as cur:
        cur.execute("""
            INSERT INTO arbw.embedding_condition
                (provider_code, model_id, model_revision, dimensions,
                 lifecycle_state)
            VALUES ('synthetic', 'synthetic', 'one', 3, 'ACTIVE')
        """)
        with pytest.raises(psycopg.errors.UniqueViolation):
            cur.execute("""
                INSERT INTO arbw.embedding_condition
                    (provider_code, model_id, model_revision, dimensions,
                     lifecycle_state)
                VALUES ('synthetic', 'synthetic', 'two', 3, 'ACTIVE')
            """)
        run = uuid.uuid4()
        cur.execute("""
            INSERT INTO arbw.sync_run(execution_id, trigger_type, mode)
            VALUES (%s, 'manual', 'normal')
        """, (run,))
        cur.execute("INSERT INTO arbw.article(account_id,wp_post_id) VALUES(1,8) RETURNING article_id")
        article_id = cur.fetchone()[0]
        cur.execute("""
            INSERT INTO arbw.generation(article_id, trigger_code, created_by_execution_id)
            VALUES (%s, 'added', %s)
        """, (article_id, run))
        with pytest.raises(psycopg.errors.UniqueViolation):
            cur.execute("""
                INSERT INTO arbw.generation(article_id, trigger_code, created_by_execution_id)
                VALUES (%s, 'recovery', %s)
            """, (article_id, run))


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_synthetic_schema_applies_exact_design_state_code_checks(blank):
    with blank.cursor() as cur:
        cur.execute("INSERT INTO arbw.article(account_id,wp_post_id) VALUES(1,110) RETURNING article_id")
        article_id = cur.fetchone()[0]
        with pytest.raises(psycopg.errors.CheckViolation):
            cur.execute("""
                INSERT INTO arbw.article_state(article_id,state_code)
                VALUES (%s, 'ST-99')
            """, (article_id,))
        cur.execute("""
            INSERT INTO arbw.article_state(article_id,state_code,publication_code)
            VALUES (%s, 'ST-01', 'PUB-01')
        """, (article_id,))
        with pytest.raises(psycopg.errors.CheckViolation):
            cur.execute("""
                UPDATE arbw.article_state SET phase_code='PH-999'
                WHERE article_id = %s
            """, (article_id,))


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_application_role_permissions_are_minimal(db):
    checks = [
        ("db_sync", "arbw.article", "INSERT", True),
        ("db_sync", "arbw.schema_migration", "INSERT", False),
        ("db_sync", "arbw.event_log", "SELECT", True),
        ("db_sync", "arbw.event_log", "INSERT", True),
        ("db_sync", "arbw.event_log", "UPDATE", False),
        ("db_sync", "arbw.event_log", "DELETE", False),
        ("db_sync", "arbw.sync_run", "INSERT", True),
        ("db_sync", "arbw.sync_run", "UPDATE", True),
        ("db_sync", "arbw.sync_run", "DELETE", False),
        ("db_search", "arbw.event_log", "INSERT", True),
        ("db_search", "arbw.event_log", "UPDATE", False),
        ("db_search", "arbw.event_log", "DELETE", False),
        ("db_search", "arbw.article", "SELECT", True),
        ("db_search", "arbw.article", "UPDATE", False),
        ("db_search", "arbw.generation_work", "SELECT", False),
        ("db_monitor", "arbw.monitor_health", "SELECT", True),
        ("db_monitor", "arbw.article", "SELECT", False),
        ("db_backup", "arbw.generation_work", "SELECT", True),
        ("db_backup", "arbw.article", "UPDATE", False),
    ]
    with db.cursor() as cur:
        for principal, table, operation, expected in checks:
            cur.execute("SELECT has_table_privilege(%s, %s, %s)",
                        (principal, table, operation))
            assert cur.fetchone()[0] is expected, (principal, table, operation)
        for principal, expected in [
            ("db_sync", True),
            ("db_search", False),
            ("db_monitor", False),
            ("db_backup", False),
        ]:
            cur.execute("""
                SELECT has_function_privilege(
                    %s,
                    'arbw.finish_sync_run_guarded(uuid,text,integer,integer,integer,integer,integer)',
                    'EXECUTE'
                )
            """, (principal,))
            assert cur.fetchone()[0] is expected
        cur.execute("""
            SELECT p.prosecdef
            FROM pg_proc p
            WHERE p.oid =
              'arbw.finish_sync_run_guarded(uuid,text,integer,integer,integer,integer,integer)'::regprocedure
        """)
        assert cur.fetchone() == (False,)


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_db_sync_has_no_schema_create_privileges(db):
    with db.cursor() as cur:
        cur.execute("SELECT has_schema_privilege('db_sync','arbw','CREATE')")
        assert cur.fetchone() == (False,)
        cur.execute("SELECT has_schema_privilege('db_search','arbw','CREATE')")
        assert cur.fetchone() == (False,)
        cur.execute("SELECT has_schema_privilege('db_migrator','arbw','CREATE')")
        assert cur.fetchone() == (True,)


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_monitor_view_exposes_only_counts(blank):
    with blank.cursor() as cur:
        cur.execute("SELECT * FROM arbw.monitor_health")
        row = cur.fetchone()
        assert row == (0, 0, 0, 0)
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='arbw' AND table_name='monitor_health'")
        assert {x[0] for x in cur.fetchall()} == {
            "article_count", "lock_count", "running_count", "active_condition_count"
        }


def test_only_the_named_migration_principal_may_apply_initial_schema():
    source = (MIGRATIONS / "001_initial_schema.sql.in").read_text(encoding="utf-8")
    assert "current_user <> 'db_migrator'" in source
    assert "SET LOCAL ROLE db_owner" in source
    assert "CREATE SCHEMA arbw;" in source
    assert "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA arbw FROM PUBLIC" in source
    assert "GRANT EXECUTE ON FUNCTION arbw.finish_sync_run_guarded(" in source


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_actual_sync_principal_can_run_lock_lifecycle(blank):
    """Check execution as the limited application role, not as DB superuser."""
    run_id = uuid.uuid4()
    with blank.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.sync_run(execution_id, trigger_type, mode) "
            "VALUES(%s, 'manual', 'normal')", (run_id,)
        )
        cur.execute("INSERT INTO arbw.article(account_id,wp_post_id) VALUES(1,180) RETURNING article_id")
        article_id = cur.fetchone()[0]
        cur.execute("SET ROLE db_sync")
        try:
            cur.execute(
                "SELECT current_user, has_schema_privilege(current_user,'arbw','CREATE')"
            )
            assert cur.fetchone() == ("db_sync", False)
            cur.execute(
                "INSERT INTO arbw.article_lock "
                "(article_id, owner_execution_id, owner_token) "
                "VALUES(%s,%s, gen_random_uuid()) RETURNING owner_token",
                (article_id, run_id)
            )
            token = cur.fetchone()[0]
            cur.execute(
                "SELECT * FROM arbw.finish_sync_run_guarded"
                "(%s,'SUCCESS',1,0,0,0,1)", (run_id,)
            )
            assert cur.fetchall() == []
            cur.execute(
                "DELETE FROM arbw.article_lock "
                "WHERE article_id=%s AND owner_token=%s RETURNING article_id",
                (article_id, token)
            )
            assert cur.fetchone() == (article_id,)
            cur.execute(
                "SELECT * FROM arbw.finish_sync_run_guarded"
                "(%s,'SUCCESS',1,0,0,0,1)", (run_id,)
            )
            assert cur.fetchall() == [(str(run_id), "SUCCESS")]
        finally:
            cur.execute("RESET ROLE")


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_actual_search_principal_cannot_update_article(blank):
    with blank.cursor() as cur:
        cur.execute("INSERT INTO arbw.article(account_id,wp_post_id) VALUES(1,181)")
        cur.execute("SET ROLE db_search")
        try:
            cur.execute("SELECT COUNT(*) FROM arbw.article")
            assert cur.fetchone() == (1,)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute("UPDATE arbw.article SET baseline_exists=true WHERE wp_post_id=181")
        finally:
            cur.execute("RESET ROLE")


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_event_log_append_only_enforced_for_db_sync_and_db_search(blank):
    """Actual limited-role operations, not just an ACL metadata inspection."""
    run_id = uuid.uuid4()
    with blank.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.sync_run(execution_id, trigger_type, mode) "
            "VALUES(%s, 'manual', 'normal')", (run_id,)
        )
        for role in ("db_sync", "db_search"):
            cur.execute(f"SET ROLE {role}")
            try:
                cur.execute("""
                    INSERT INTO arbw.event_log (
                        execution_id, component_code, function_id, event_code,
                        safe_detail
                    ) VALUES (%s,'CMP-06','STAT-03','lock_skipped','{}'::jsonb)
                """, (run_id,))
                # db_search is INSERT-only and cannot use RETURNING, which
                # would require SELECT on the returned event_id column.
                assert cur.rowcount == 1
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute(
                        "UPDATE arbw.event_log SET event_code='tampered' "
                        "WHERE event_code='lock_skipped'"
                    )
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute(
                        "DELETE FROM arbw.event_log WHERE event_code='lock_skipped'"
                    )
            finally:
                cur.execute("RESET ROLE")
        cur.execute("SELECT COUNT(*) FROM arbw.event_log")
        assert cur.fetchone() == (2,)
        cur.execute("SELECT DISTINCT event_code FROM arbw.event_log")
        assert cur.fetchall() == [("lock_skipped",)]


@pytest.mark.skipif(not __import__("os").environ.get("ARBW_TEST_POSTGRES_DSN"),
                    reason="requires isolated Postgres")
def test_db_sync_can_update_run_but_cannot_delete_run_retention_record(blank):
    run_id = uuid.uuid4()
    with blank.cursor() as cur:
        cur.execute("SET ROLE db_sync")
        try:
            cur.execute(
                "INSERT INTO arbw.sync_run(execution_id,trigger_type,mode) "
                "VALUES(%s,'manual','normal')", (run_id,)
            )
            cur.execute(
                "UPDATE arbw.sync_run SET target_count=0 WHERE execution_id=%s",
                (run_id,)
            )
            assert cur.rowcount == 1
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute("DELETE FROM arbw.sync_run WHERE execution_id=%s", (run_id,))
        finally:
            cur.execute("RESET ROLE")
        cur.execute("SELECT target_count FROM arbw.sync_run WHERE execution_id=%s", (run_id,))
        assert cur.fetchone() == (0,)


def test_event_append_only_permission_in_initial_schema_source():
    source = (MIGRATIONS / "001_initial_schema.sql.in").read_text(encoding="utf-8")
    assert "GRANT SELECT, INSERT ON arbw.event_log TO db_sync;" in source
    assert "GRANT SELECT, INSERT, UPDATE ON arbw.sync_run TO db_sync;" in source
    assert "arbw.chunk_embedding, arbw.article_lock" in source
