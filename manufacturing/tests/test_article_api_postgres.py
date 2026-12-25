"""R3 A03/A04 SQL against disposable PostgreSQL, including actual db_search ACL."""
import hashlib
import json
from pathlib import Path
import uuid

import psycopg
import pytest

from manufacturing.migrations.render_article_api import render

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sql"


def test_migration_0016_hash_and_privileges(db):
    digest = hashlib.sha256((ROOT / "migrations/016_article_api.sql.in").read_text(
        encoding="utf-8").encode("utf-8")).hexdigest()
    with db.cursor() as c:
        c.execute("SELECT source_sha256 FROM arbw.schema_migration WHERE migration_id='0016_article_api'")
        assert c.fetchone() == (digest,)
        for view in ("published_article_list", "published_article_body"):
            for role, allowed in (("db_search", True), ("db_sync", False), ("db_monitor", False)):
                c.execute("SELECT has_table_privilege(%s,%s,'SELECT'),"
                          "has_table_privilege(%s,%s,'UPDATE')",
                          (role, "arbw."+view, role, "arbw."+view))
                assert c.fetchone() == (allowed, False)
        c.execute("SELECT has_table_privilege('db_search','arbw.generation_work','SELECT'),"
                  "has_table_privilege('db_search','arbw.account','SELECT')")
        assert c.fetchone() == (False, False)
        c.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException, match="ARBW_0016_ALREADY_APPLIED"):
                c.execute(render(), prepare=False)
        finally:
            c.execute("ROLLBACK")
            c.execute("RESET ROLE")


def test_article_api_sql_latest_only_same_post_id_across_sites(db):
    list_sql = (SQL / "n8n_article_list.sql").read_text(encoding="utf-8")
    body_sql = (SQL / "n8n_article_body.sql").read_text(encoding="utf-8").replace("$1::", "%s::").replace("$2::", "%s::")
    with db.cursor() as c:
        c.execute("BEGIN")
        try:
            c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                      "arbw.article,arbw.sync_run,arbw.embedding_condition RESTART IDENTITY CASCADE")
            run = uuid.uuid4()
            c.execute("INSERT INTO arbw.sync_run(execution_id,trigger_type,mode) VALUES(%s,'manual','normal')", (run,))
            accounts = []
            for site in ("r3-api-test-a", "r3-api-test-b"):
                c.execute("INSERT INTO arbw.account(site_id) VALUES(%s) RETURNING account_id", (site,))
                accounts.append(c.fetchone()[0])

            def article(account, wp):
                c.execute("INSERT INTO arbw.article(account_id,wp_post_id) VALUES(%s,%s) RETURNING article_id",
                          (account, wp))
                return c.fetchone()[0]

            def generation(a, label, published=True, current=True):
                body = "<p>" + label + "</p>"
                digest = hashlib.sha256(body.encode()).hexdigest()
                c.execute("INSERT INTO arbw.generation(article_id,trigger_code,created_by_execution_id,published_at)"
                          " VALUES(%s,'added',%s,%s::timestamptz) RETURNING generation_id",
                          (a, run, "2026-11-29T00:00:00Z" if published else None))
                g = c.fetchone()[0]
                c.execute("INSERT INTO arbw.generation_metadata(generation_id,title,source_url,wp_modified_at,"
                          "fetched_post_type,fetched_status) VALUES(%s,%s,%s,'2026-11-29T00:00:00Z','post','publish')",
                          (g, label, "https://example.invalid/"+label))
                c.execute("INSERT INTO arbw.generation_work(generation_id,raw_body,content_sha256) VALUES(%s,%s,%s)",
                          (g, body, digest))
                if current:
                    c.execute("UPDATE arbw.article SET current_generation_id=%s WHERE article_id=%s", (g, a))
                return digest

            a = article(accounts[0], 10)
            generation(a, "old")
            expected_sha = generation(a, "latest")
            generation(a, "pending", published=False, current=False)
            c.execute("INSERT INTO arbw.article_keyword(article_id,keyword,source,evidence)"
                      " VALUES(%s,'keyword','shaman_queue','{\"queue\":1}')", (a,))
            b = article(accounts[1], 10)
            generation(b, "other-site")
            hidden = article(accounts[0], 20)
            generation(hidden, "suppressed")
            c.execute("INSERT INTO arbw.search_suppression(article_id,reason_code) VALUES(%s,'complete_deleted')", (hidden,))
            generation(article(accounts[0], 30), "unpublished", published=False)
            article(accounts[0], 40)

            c.execute("SET LOCAL ROLE db_search")
            c.execute(list_sql)
            rows = c.fetchone()[0]
            assert rows == [
                {"site_id": "r3-api-test-a", "wp_post_id": "10", "title": "latest",
                 "url": "https://example.invalid/latest", "keyword": "keyword",
                 "keyword_source": "shaman_queue", "keyword_evidence": {"queue": 1}},
                {"site_id": "r3-api-test-b", "wp_post_id": "10", "title": "other-site",
                 "url": "https://example.invalid/other-site", "keyword": None,
                 "keyword_source": None, "keyword_evidence": None},
            ]
            c.execute(body_sql, ("r3-api-test-a", "10"))
            row = c.fetchone()
            assert row[:2] == ("latest", "https://example.invalid/latest")
            assert row[3:] == ("<p>latest</p>", expected_sha)
            c.execute(body_sql, ("r3-api-test-b", "10"))
            assert c.fetchone()[0] == "other-site"
            for site, wp in (("r3-api-test-a", "20"), ("r3-api-test-a", "30"),
                             ("r3-api-test-a", "40"), ("unknown", "10"), ("' OR 1=1 --", "10")):
                c.execute(body_sql, (site, wp))
                assert c.fetchone() is None
            c.execute("RESET ROLE")
            c.execute("TRUNCATE arbw.article RESTART IDENTITY CASCADE")
            c.execute("SET LOCAL ROLE db_search")
            c.execute(list_sql)
            assert c.fetchone() == ([],)
        finally:
            c.execute("ROLLBACK")
            c.execute("RESET ROLE")
