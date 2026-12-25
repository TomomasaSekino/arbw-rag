"""0011 multi-site isolation tests (requires isolated PostgreSQL)."""
import os
import uuid
import pytest
import psycopg

from manufacturing.migrations.render_multi_site import render
pytestmark=pytest.mark.skipif(not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
                              reason="requires disposable PG16/pgvector")

def test_site_id_resolution_is_idempotent(db):
    with db.cursor() as cur:
        cur.execute("SELECT arbw.resolve_account_id('site-a')")
        first=cur.fetchone()[0]
        cur.execute("SELECT arbw.resolve_account_id('site-a')")
        second=cur.fetchone()[0]
        assert first==second

def test_two_sites_same_wp_id_distinct_articles(db):
    run=uuid.uuid4()
    with db.cursor() as cur:
        cur.execute("INSERT INTO arbw.sync_run(execution_id,trigger_type,mode) "
                    "VALUES (%s,'manual','normal')",(run,))
        cur.execute("SELECT arbw.resolve_account_id('site-a')")
        a=cur.fetchone()[0]
        cur.execute("SELECT arbw.resolve_account_id('site-b')")
        b=cur.fetchone()[0]
        assert a!=b
        for account in (a,b):
            cur.execute("SELECT * FROM arbw.begin_if02_article(%s,%s,%s)",
                        (run,account,42))
            article,token,status=cur.fetchone()
            assert status=="READY"
            cur.execute("SELECT * FROM arbw.finish_if02_article(%s,%s,%s,'failed',NULL)",
                        (run,int(article),uuid.UUID(token)))
        cur.execute("SELECT account_id,wp_post_id FROM arbw.article "
                    "WHERE wp_post_id=42 ORDER BY account_id")
        assert cur.fetchall()==[(a,42),(b,42)]

def test_0011_render_contract():
    sql=render()
    assert "0010_tx11_successor" in sql
    assert "0011_multi_site" in sql
    assert "article_account_wp_post_id_key" in sql
