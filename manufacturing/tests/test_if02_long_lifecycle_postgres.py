"""Real PostgreSQL 16+pgvector: durable IF-02 lock, heartbeat and TX-04 staging.

This exercises migration 0003 applied after the real initial schema. No n8n,
WP site or live DB connections. All values are synthetic fixtures.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import uuid

import psycopg
import pytest

from manufacturing.migrations.render_if02_lifecycle import render


pytestmark = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="requires disposable PostgreSQL service",
)
RUN_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
EXTERNAL_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")


@pytest.fixture
def clean(db):
    with db.cursor() as cur:
        cur.execute(
            "TRUNCATE arbw.article_lock, arbw.event_log, arbw.article_state,"
            " arbw.article, arbw.sync_run RESTART IDENTITY CASCADE"
        )
    return db


def start(conn, run=RUN_ID):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.sync_run(execution_id,trigger_type,mode)"
            " VALUES (%s,'manual','normal')",
            (run,),
        )


def begin(conn, run=RUN_ID, post=42):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.begin_if02_article(%s,1,%s)", (run, post),
        )
        return cur.fetchall()


def heartbeat(conn, article_id, token, run=RUN_ID):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.heartbeat_if02_article(%s,%s,%s)",
            (run, article_id, token),
        )
        return cur.fetchall()


def finish(conn, article_id, token, outcome="failed", snapshot=None, run=RUN_ID):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.finish_if02_article(%s,%s,%s,%s,%s)",
            (run, article_id, token, outcome,
             json.dumps(snapshot) if snapshot is not None else None),
        )
        return cur.fetchall()


def snapshot(post=42, run=RUN_ID):
    return {
        "request_id": str(run), "wp_post_id": str(post),
        "recheck_status": "in_scope",
        "article": {
            "post_modified_gmt": "2026-10-21 00:00:00",
            "post_date_gmt": "2026-10-20 00:00:00",
            "post_title": "Synthetic Title",
            "post_content": "<p>synthetic-only-content</p>",
            "url": "https://example.org/articles/42",
            "category_ids": ["3"], "tag_ids": ["9", "10"],
        },
    }


def test_lock_persists_between_sql_calls_and_heartbeat_with_correct_token(clean):
    start(clean)
    article_id, token, outcome = begin(clean)[0]
    assert outcome == "READY"
    assert uuid.UUID(token)
    assert heartbeat(clean, int(article_id), uuid.UUID(token)) == [(article_id,)]
    assert heartbeat(clean, int(article_id), uuid.uuid4()) == []
    assert heartbeat(clean, int(article_id), uuid.UUID(token), run=EXTERNAL_ID) == []
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone() == (1,)
        cur.execute(
            "SELECT * FROM arbw.finish_sync_run_guarded"
            "(%s,'SUCCESS',1,0,0,0,0)", (RUN_ID,),
        )
        assert cur.fetchall() == []
        cur.execute(
            "SELECT result_code,ended_at FROM arbw.sync_run WHERE execution_id=%s",
            (RUN_ID,),
        )
        assert cur.fetchone() == ("RUNNING", None)
    assert finish(clean, int(article_id), uuid.UUID(token)) == [
        (article_id, "ERROR", None)
    ]
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert cur.fetchone() == (0,)


def test_contending_execution_does_not_steal_or_release_owner(clean):
    start(clean)
    start(clean, EXTERNAL_ID)
    article_id, token, outcome = begin(clean)[0]
    assert outcome == "READY"
    others = begin(clean, EXTERNAL_ID)
    assert others == [(article_id, None, "SKIPPED")]
    with clean.cursor() as cur:
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (RUN_ID, uuid.UUID(token))
        cur.execute("SELECT event_code,result_code,safe_detail FROM arbw.event_log")
        assert cur.fetchone() == ("lock_skipped", "SKIPPED", {})
    with pytest.raises(psycopg.errors.NoDataFound):
        finish(clean, int(article_id), uuid.uuid4(), run=EXTERNAL_ID)
    assert finish(clean, int(article_id), uuid.UUID(token), outcome="out_of_scope") == [
        (article_id, "DEFERRED", None)
    ]


def test_verified_snapshot_is_staged_without_publication_or_suppression(clean):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    result = finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    assert result[0][:2] == (article_id, "DEFERRED")
    gen_id = int(result[0][2])
    assert gen_id > 0
    with clean.cursor() as cur:
        cur.execute("""
            SELECT g.generation_id,g.trigger_code,g.published_at,
                   gm.title,gm.source_url,gm.category_ids,gm.tag_ids,
                   gm.fetched_post_type,gm.fetched_status,
                   w.raw_body,w.content_sha256
            FROM arbw.generation g
            JOIN arbw.generation_metadata gm USING(generation_id)
            JOIN arbw.generation_work w USING(generation_id)
            WHERE g.article_id=%s
        """, (article_id,))
        entry = cur.fetchone()
        assert entry[0:3] == (gen_id, "added", None)
        assert entry[3:9] == (
            doc["article"]["post_title"], doc["article"]["url"],
            doc["article"]["category_ids"], doc["article"]["tag_ids"],
            "post", "publish",
        )
        assert entry[9] == doc["article"]["post_content"]
        assert entry[10].strip() == hashlib.sha256(
            doc["article"]["post_content"].encode("utf-8")
        ).hexdigest()
        cur.execute(
            "SELECT state_code,phase_code,publication_code,version "
            "FROM arbw.article_state WHERE article_id=%s", (article_id,),
        )
        assert cur.fetchone() == ("ST-02", "PH-2", "PUB-01", 1)
        cur.execute("SELECT COUNT(*) FROM arbw.search_suppression")
        assert cur.fetchone() == (0,)
        cur.execute(
            "SELECT count(*) FROM arbw.article WHERE current_generation_id IS NOT NULL"
        )
        assert cur.fetchone() == (0,)
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone() == (0,)


def test_wrong_or_mismatched_snapshot_rolls_back_and_keeps_owner_lock(clean):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot(post=43)
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_SNAPSHOT_INVALID"):
        finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.generation")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone() == (1,)
    assert finish(clean, int(article_id), uuid.UUID(token), "failed") == [
        (article_id, "ERROR", None)
    ]


def test_staging_second_open_generation_is_rejected_preserving_existing_work(clean):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    finish(clean, int(article_id), uuid.UUID(token), "in_scope", snapshot())
    new_article, second_token, outcome = begin(clean)[0]
    assert new_article == article_id and outcome == "READY"
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_OPEN_GENERATION"):
        finish(clean, int(article_id), uuid.UUID(second_token),
               "in_scope", snapshot())
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.generation WHERE published_at IS NULL")
        assert cur.fetchone() == (1,)
    finish(clean, int(article_id), uuid.UUID(second_token), "failed")


def test_invalid_run_is_rejected_even_when_article_exists(clean):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    with clean.cursor() as cur:
        cur.execute(
            "UPDATE arbw.sync_run SET result_code='FAILURE',ended_at=CURRENT_TIMESTAMP"
            " WHERE execution_id=%s", (RUN_ID,),
        )
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_INACTIVE_RUN"):
        begin(clean, RUN_ID)
    assert heartbeat(clean, int(article_id), uuid.UUID(token)) == []
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_INACTIVE_RUN"):
        finish(clean, int(article_id), uuid.UUID(token))


def test_failed_if02_does_not_mutate_article_baseline_or_existing_publication(clean):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    finish(clean, int(article_id), uuid.UUID(token), "out_of_scope")
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.generation")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT state_code,publication_code FROM arbw.article_state")
        assert cur.fetchone() == ("ST-01", "PUB-01")


def test_db_sync_can_call_functions_but_search_cannot(clean):
    start(clean)
    with clean.cursor() as cur:
        cur.execute("SET ROLE db_sync")
        try:
            cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)", (RUN_ID,))
            row = cur.fetchone()
            assert row[2] == "READY"
            cur.execute(
                "SELECT * FROM arbw.heartbeat_if02_article(%s,%s,%s)",
                (RUN_ID,int(row[0]),uuid.UUID(row[1])),
            )
            assert cur.fetchall() == [(row[0],)]
            cur.execute(
                "SELECT * FROM arbw.finish_if02_article(%s,%s,%s,'failed',NULL)",
                (RUN_ID,int(row[0]),uuid.UUID(row[1])),
            )
            assert cur.fetchall() == [(row[0], "ERROR", None)]
        finally:
            cur.execute("RESET ROLE")
        cur.execute("SET ROLE db_search")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,43)", (RUN_ID,))
        finally:
            cur.execute("RESET ROLE")


def test_versioned_migration_journal_and_role_gate(db):
    source = render()
    expected = re.search(
        r"VALUES \('0003_if02_long_lifecycle', '([0-9a-f]{64})'\)", source
    ).group(1)
    with db.cursor() as cur:
        cur.execute(
            "SELECT source_sha256 FROM arbw.schema_migration "
            "WHERE migration_id='0003_if02_long_lifecycle'"
        )
        assert cur.fetchone()[0].strip() == expected
        cur.execute("SELECT current_user")
        assert cur.fetchone()[0] != "db_migrator"
        with pytest.raises(psycopg.errors.RaiseException, match="ARBW_MIGRATION_ROLE_REQUIRED"):
            cur.execute(source, prepare=False)
        cur.execute("ROLLBACK")


def test_second_database_session_observes_durable_owner_and_cannot_steal(clean):
    start(clean)
    start(clean, EXTERNAL_ID)
    first_id, token, result = begin(clean)[0]
    assert result == "READY"
    dsn = os.environ["ARBW_TEST_POSTGRES_DSN"]
    with psycopg.connect(dsn, autocommit=True, prepare_threshold=None) as outsider:
        denied = begin(outsider, EXTERNAL_ID)[0]
        assert denied == (first_id, None, "SKIPPED")
        assert heartbeat(outsider, int(first_id), uuid.UUID(token), EXTERNAL_ID) == []
        with pytest.raises(psycopg.errors.NoDataFound):
            finish(outsider, int(first_id), uuid.UUID(token),
                   "failed", run=EXTERNAL_ID)
        # The owner transaction committed; this lock is still present.
        with outsider.cursor() as c:
            c.execute(
                "SELECT owner_execution_id,owner_token FROM arbw.article_lock"
            )
            assert c.fetchone() == (RUN_ID, uuid.UUID(token))
    assert finish(clean, int(first_id), uuid.UUID(token), "failed") == [
        (first_id, "ERROR", None)
    ]
    with psycopg.connect(dsn, autocommit=True, prepare_threshold=None) as outsider:
        owned = begin(outsider, EXTERNAL_ID)[0]
        assert owned[0] == first_id and owned[2] == "READY"
        assert owned[1] != token
        finish(outsider, int(first_id), uuid.UUID(owned[1]), "failed", run=EXTERNAL_ID)


def test_failed_generation_metadata_insert_is_atomic_and_owner_remains(clean):
    start(clean)
    article_id, token, outcome = begin(clean)[0]
    assert outcome == "READY"
    with clean.cursor() as c:
        c.execute("""
            CREATE FUNCTION arbw.fixture_reject_if02_metadata()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'synthetic metadata transaction failure';
            END; $$
        """)
        c.execute("""
            CREATE TRIGGER fixture_reject_if02_metadata
            BEFORE INSERT ON arbw.generation_metadata
            FOR EACH ROW EXECUTE FUNCTION arbw.fixture_reject_if02_metadata()
        """)
    try:
        with pytest.raises(psycopg.errors.RaiseException):
            finish(clean, int(article_id), uuid.UUID(token),
                   "in_scope", snapshot())
        with clean.cursor() as c:
            c.execute("SELECT COUNT(*) FROM arbw.generation")
            assert c.fetchone() == (0,)
            c.execute("SELECT COUNT(*) FROM arbw.generation_work")
            assert c.fetchone() == (0,)
            c.execute("SELECT state_code,phase_code FROM arbw.article_state")
            assert c.fetchone() == ("ST-01", None)
            c.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
            assert c.fetchone() == (RUN_ID, uuid.UUID(token))
    finally:
        with clean.cursor() as c:
            c.execute("DROP TRIGGER fixture_reject_if02_metadata ON arbw.generation_metadata")
            c.execute("DROP FUNCTION arbw.fixture_reject_if02_metadata()")
        assert finish(clean, int(article_id), uuid.UUID(token), "failed") == [
            (article_id, "ERROR", None)
        ]


@pytest.mark.parametrize("url", [
    "https://example.org", "https://example.org/", "https://example.org?q=1",
])
def test_if02_staging_accepts_absolute_http_url_without_a_path(clean, url):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    doc["article"]["url"] = url
    result = finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    assert result[0][1] == "DEFERRED"
    with clean.cursor() as cur:
        cur.execute("SELECT source_url FROM arbw.generation_metadata")
        assert cur.fetchone() == (url,)


@pytest.mark.parametrize("url", [
    "ftp://example.org", "https://user:password@example.org/",
    "file:///etc/passwd", "/relative",
])
def test_if02_staging_rejects_unapproved_url_forms(clean, url):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    doc["article"]["url"] = url
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_SNAPSHOT_INVALID"):
        finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.generation")
        assert cur.fetchone() == (0,)
    finish(clean, int(article_id), uuid.UUID(token), "failed")


@pytest.mark.parametrize("missing", [
    "request_id", "wp_post_id", "recheck_status", "article",
])
def test_if02_missing_envelope_key_fails_closed_in_actual_database(clean, missing):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    doc.pop(missing)
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_SNAPSHOT_INVALID"):
        finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.generation")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT COUNT(*) FROM arbw.generation_work")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone() == ("ST-01", None)
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (RUN_ID, uuid.UUID(token))
    finish(clean, int(article_id), uuid.UUID(token), "failed")


@pytest.mark.parametrize("missing", [
    "post_title", "post_content", "url", "post_modified_gmt",
    "post_date_gmt", "category_ids", "tag_ids",
])
def test_if02_missing_article_key_fails_closed_in_actual_database(clean, missing):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    doc["article"].pop(missing)
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_SNAPSHOT_INVALID"):
        finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.generation")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT COUNT(*) FROM arbw.generation_metadata")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT COUNT(*) FROM arbw.generation_work")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone() == ("ST-01", None)
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (RUN_ID, uuid.UUID(token))
    finish(clean, int(article_id), uuid.UUID(token), "failed")


@pytest.mark.parametrize("path", [
    ("request_id",), ("wp_post_id",), ("recheck_status",), ("article",),
    ("article", "post_title"), ("article", "post_content"),
    ("article", "url"), ("article", "post_modified_gmt"),
    ("article", "post_date_gmt"), ("article", "category_ids"),
    ("article", "tag_ids"),
])
def test_if02_null_in_required_snapshot_field_never_stages(clean, path):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    if len(path) == 1:
        doc[path[0]] = None
    else:
        doc[path[0]][path[1]] = None
    # TX-04 permits JSON null for post_date_gmt but the key is required.
    if path == ("article", "post_date_gmt"):
        result = finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
        assert result[0][1] == "DEFERRED"
        return
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_SNAPSHOT_INVALID"):
        finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.generation")
        assert cur.fetchone() == (0,)
    finish(clean, int(article_id), uuid.UUID(token), "failed")


@pytest.mark.parametrize("extra", ["unapproved", "article_extra"])
def test_if02_rejects_extra_envelope_or_article_property(clean, extra):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    if extra == "unapproved":
        doc["unapproved"] = "not-proven"
    else:
        doc["article"]["unknown"] = "not-proven"
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_SNAPSHOT_INVALID"):
        finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.generation")
        assert cur.fetchone() == (0,)
    finish(clean, int(article_id), uuid.UUID(token), "failed")


@pytest.mark.parametrize("wrong", [
    "43", "0", "9223372036854775807", "not-a-post-id",
])
def test_if02_other_article_id_is_rejected_and_never_stages_body(clean, wrong):
    start(clean)
    article_id, token, _ = begin(clean)[0]
    doc = snapshot()
    doc["wp_post_id"] = wrong
    doc["article"]["post_content"] = "OTHER-ARTICLE-PRIVATE-BODY"
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_IF02_SNAPSHOT_INVALID"):
        finish(clean, int(article_id), uuid.UUID(token), "in_scope", doc)
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.generation_work")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (uuid.UUID(token),)
    finish(clean, int(article_id), uuid.UUID(token), "failed")
