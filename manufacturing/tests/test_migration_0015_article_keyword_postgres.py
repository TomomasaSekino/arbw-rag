"""R3 A01 migration and article-level keyword contract."""
import hashlib
from pathlib import Path
import uuid
import psycopg
import pytest
from manufacturing.migrations.render_article_keyword import render

ROOT = Path(__file__).resolve().parents[1]

def digest():
    return hashlib.sha256((ROOT / "migrations/015_article_keyword.sql.in").read_text(
        encoding="utf-8").encode("utf-8")).hexdigest()

def test_renderer():
    assert render() == (ROOT / "migrations/015_article_keyword.sql.in").read_text(
        encoding="utf-8").replace("__SOURCE_SHA256_0015__", digest())

def test_journal_and_acl(db):
    with db.cursor() as c:
        c.execute("SELECT source_sha256 FROM arbw.schema_migration WHERE migration_id='0015_article_keyword'")
        assert c.fetchone() == (digest(),)
        c.execute("SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                  "WHERE table_schema='arbw' AND table_name='article_keyword'")
        assert set(c.fetchall()) == {
            ("article_id", "bigint", "NO"), ("keyword", "text", "NO"),
            ("source", "text", "NO"), ("evidence", "jsonb", "NO"),
            ("decided_at", "timestamp with time zone", "NO"),
            ("updated_at", "timestamp with time zone", "NO"),
        }
        for role, allowed in {"db_sync": {"SELECT", "INSERT"}, "db_search": {"SELECT"},
                              "db_backup": {"SELECT"}, "db_monitor": set()}.items():
            for op in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                c.execute("SELECT has_table_privilege(%s,'arbw.article_keyword',%s)", (role, op))
                assert c.fetchone() == (op in allowed,), (role, op)

def test_gate_and_replay(db):
    with db.cursor() as c:
        for role, message in (("db_sync", "ARBW_MIGRATION_ROLE_REQUIRED"),
                              ("db_migrator", "ARBW_0015_ALREADY_APPLIED")):
            c.execute("SET ROLE " + role)
            try:
                with pytest.raises(psycopg.errors.RaiseException, match=message):
                    c.execute(render(), prepare=False)
            finally:
                c.execute("ROLLBACK")
                c.execute("RESET ROLE")

def test_constraints_and_generation_lifetime(db):
    with db.cursor() as c:
        c.execute("BEGIN")
        try:
            c.execute("INSERT INTO arbw.article(account_id,wp_post_id) "
                      "VALUES(1,9223372036854775806) RETURNING article_id")
            article = c.fetchone()[0]
            c.execute("INSERT INTO arbw.article(account_id,wp_post_id) "
                      "VALUES(1,9223372036854775805) RETURNING article_id")
            other = c.fetchone()[0]
            run = uuid.uuid4()
            c.execute("INSERT INTO arbw.sync_run(execution_id,trigger_type,mode) "
                      "VALUES(%s,'manual','normal')", (run,))
            insert = ("INSERT INTO arbw.article_keyword(article_id,keyword,source,evidence) "
                      "VALUES(%s,%s,%s,%s::jsonb)")
            c.execute("SET LOCAL ROLE db_sync")
            c.execute(insert, (article, "アジング", "shaman_queue", "{}"))
            c.execute(insert + " ON CONFLICT(article_id) DO NOTHING",
                      (article, "other", "llm", "{}"))
            assert c.rowcount == 0
            c.execute("RESET ROLE")
            for values, error in (
                ((article, "duplicate", "llm", "{}"), psycopg.errors.UniqueViolation),
                ((-1, "missing", "llm", "{}"), psycopg.errors.ForeignKeyViolation),
                ((other, "invalid", "unknown", "{}"), psycopg.errors.CheckViolation),
                ((other, " ", "llm", "{}"), psycopg.errors.CheckViolation),
                ((other, "invalid", "llm", "[]"), psycopg.errors.CheckViolation),
            ):
                c.execute("SAVEPOINT invalid_keyword")
                with pytest.raises(error):
                    c.execute(insert, values)
                c.execute("ROLLBACK TO SAVEPOINT invalid_keyword")
                c.execute("RELEASE SAVEPOINT invalid_keyword")
            c.execute(insert, (other, "アジング", "kw_file_llm", "{}"))
            select = ("SELECT keyword,source,evidence,decided_at,updated_at "
                      "FROM arbw.article_keyword WHERE article_id=%s")
            c.execute(select, (article,))
            original = c.fetchone()
            assert original[:3] == ("アジング", "shaman_queue", {})
            assert original[3] == original[4]
            generations = []
            for trigger in ("added", "updated"):
                c.execute("INSERT INTO arbw.generation(article_id,trigger_code,"
                          "created_by_execution_id,published_at) "
                          "VALUES(%s,%s,%s,CURRENT_TIMESTAMP) RETURNING generation_id",
                          (article, trigger, run))
                generation = c.fetchone()[0]
                generations.append(generation)
                c.execute("UPDATE arbw.article SET current_generation_id=%s WHERE article_id=%s",
                          (generation, article))
            c.execute("DELETE FROM arbw.generation WHERE generation_id=%s", (generations[0],))
            c.execute("SET LOCAL ROLE db_search")
            c.execute(select, (article,))
            assert c.fetchone() == original
            c.execute("RESET ROLE")
            c.execute("DELETE FROM arbw.article WHERE article_id=%s", (other,))
            c.execute(select, (other,))
            assert c.fetchone() is None
        finally:
            c.execute("ROLLBACK")
            c.execute("RESET ROLE")
