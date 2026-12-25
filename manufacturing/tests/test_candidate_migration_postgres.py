"""Versioned DB migration 0002: hash, role gate, idempotence and grants."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

import psycopg
import pytest

from manufacturing.migrations.render_candidate_lifecycle import render

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "manufacturing/migrations/002_candidate_lifecycle.sql.in"
INSTALL = ROOT / "manufacturing/sql/sync_install_candidate_lifecycle.sql"
PG_ONLY = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="requires disposable PostgreSQL migration test service",
)


def test_candidate_migration_renderer_is_deterministic_and_source_bound():
    sql = render()
    assert sql == render()
    assert sql.startswith("-- WBS-DATA-01 incremental migration 0002")
    assert "BEGIN;" in sql and sql.rstrip().endswith("COMMIT;")
    assert "__CANDIDATE_LIFECYCLE_SQL__" not in sql
    assert "__CANDIDATE_MIGRATION_SHA256__" not in sql
    assert INSTALL.read_text(encoding="utf-8").strip() in sql
    assert re.search(r"VALUES \('0002_candidate_lifecycle', '[a-f0-9]{64}'\)", sql)


def test_candidate_migration_renderer_cli_never_contacts_database(tmp_path):
    output = tmp_path / "002.sql"
    path = ROOT / "manufacturing/migrations/render_candidate_lifecycle.py"
    missing = subprocess.run(
        [sys.executable, str(path)], capture_output=True,
        text=True, timeout=10, check=False,
    )
    assert missing.returncode != 0 and not output.exists()
    result = subprocess.run(
        [sys.executable, str(path), "--output", str(output)],
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert result.returncode == 0
    assert output.read_text(encoding="utf-8") == render()
    assert "psycopg.connect" not in path.read_text(encoding="utf-8")


def test_migration_gates_are_explicit_and_app_roles_have_no_ddl():
    text = MIGRATION.read_text(encoding="utf-8")
    assert "current_user <> 'db_migrator'" in text
    assert "pg_try_advisory_xact_lock" in text
    assert "0001_initial_schema" in text
    assert "0002_candidate_lifecycle" in text
    assert "SET LOCAL ROLE db_owner" in text


@PG_ONLY
def test_candidate_migration_journal_matches_rendered_sql_hash(db):
    expected = re.search(
        r"VALUES \('0002_candidate_lifecycle', '([0-9a-f]{64})'\)", render()
    ).group(1)
    with db.cursor() as c:
        c.execute("SELECT migration_id, source_sha256 FROM arbw.schema_migration "
                  "WHERE migration_id IN ('0001_initial_schema','0002_candidate_lifecycle') "
                  "ORDER BY migration_id")
        results = c.fetchall()
        assert [x[0] for x in results] == [
            "0001_initial_schema", "0002_candidate_lifecycle",
        ]
        assert results[1][1].strip() == expected


@PG_ONLY
def test_candidate_migration_reapply_is_rejected_before_function_change(db):
    with db.cursor() as c:
        with pytest.raises(psycopg.errors.RaiseException) as exc:
            c.execute(render(), prepare=False)
        assert "ARBW_MIGRATION_ROLE_REQUIRED" in str(exc.value)
        # The CI's current superuser is NOT the db_migrator role.
        c.execute("ROLLBACK")
        c.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException) as dup:
                c.execute(render(), prepare=False)
            assert "ARBW_CANDIDATE_MIGRATION_ALREADY_APPLIED" in str(dup.value)
            c.execute("ROLLBACK")
        finally:
            c.execute("RESET ROLE")
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.schema_migration")
        assert c.fetchone()[0] >= 9


@PG_ONLY
def test_candidate_function_acl_and_invoker_mode(db):
    with db.cursor() as c:
        c.execute("""
            SELECT prosecdef
            FROM pg_proc
            WHERE oid = 'arbw.process_sync_candidate_lifecycle(uuid,bigint,bigint,text)'::regprocedure
        """)
        assert c.fetchone() == (False,)
        for name, expected in [
            ("db_sync", True),
            ("db_search", False),
            ("db_monitor", False),
            ("db_backup", False),
        ]:
            c.execute("""
                SELECT has_function_privilege(
                    %s, 'arbw.process_sync_candidate_lifecycle(uuid,bigint,bigint,text)',
                    'EXECUTE'
                )
            """, (name,))
            assert c.fetchone() == (expected,)
