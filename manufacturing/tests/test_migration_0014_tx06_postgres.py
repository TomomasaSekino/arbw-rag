"""Migration 0014: only TX06's disallowed SELECT-row lock is removed."""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import re
import psycopg
import pytest

from manufacturing.migrations.render_tx06_condition_lock import render

pytestmark = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="isolated PG16+pgvector required",
)
ROOT = Path(__file__).resolve().parents[1]


def test_0014_renderer_makes_exact_single_change():
    template = (ROOT / "migrations/014_tx06_condition_lock.sql.in").read_text()
    src = (ROOT / "sql/sync_install_tx06_embeddings.sql").read_text()
    assert src.count(" FOR SHARE OF ec;") == 1
    fixed = src.replace(" FOR SHARE OF ec;", ";")
    digest = hashlib.sha256((template + "\0" + src).encode()).hexdigest()
    expected = template.replace("__INSTALL_0014__", fixed).replace(
        "__SOURCE_SHA256_0014__", digest)
    assert render() == expected
    assert "FOR SHARE OF ec" not in render()
    assert "GRANT UPDATE" not in render()
    assert "SET LOCAL ROLE db_owner;" in render()


def test_0014_pg_function_acl_and_replay_rejected(db):
    with db.cursor() as c:
        c.execute("SELECT source_sha256 FROM arbw.schema_migration "
                  "WHERE migration_id='0014_tx06_condition_lock'")
        assert c.fetchone() is not None
        c.execute("SELECT pg_get_functiondef("
                  "'arbw.commit_tx06_embeddings(uuid,bigint,uuid,bigint,bigint,"
                  "text,text,text,jsonb)'::regprocedure)")
        function = c.fetchone()[0]
        assert "FOR SHARE OF ec" not in function
        assert "p_provider IS DISTINCT FROM v_provider" in function
        c.execute("SELECT prosecdef FROM pg_proc WHERE oid="
                  "'arbw.commit_tx06_embeddings(uuid,bigint,uuid,bigint,bigint,"
                  "text,text,text,jsonb)'::regprocedure")
        assert c.fetchone() == (False,)
        c.execute("SELECT has_table_privilege('db_sync',"
                  "'arbw.embedding_condition','SELECT'),"
                  "has_table_privilege('db_sync',"
                  "'arbw.embedding_condition','UPDATE')")
        assert c.fetchone() == (True,False)
        c.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException,
                               match="ARBW_0014_ALREADY_APPLIED"):
                c.execute(render(),prepare=False)
            c.execute("ROLLBACK")
        finally:
            c.execute("RESET ROLE")
