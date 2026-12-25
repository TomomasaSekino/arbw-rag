"""Owner-bound TX-07 with independent, strict WP recheck and atomic publication.

Only synthetic entries in ephemeral PG16+pgvector; never connects to WordPress.
"""
from __future__ import annotations
import json
import os
import re
import uuid
import psycopg
import pytest

from manufacturing.migrations.render_tx07_publication import render
from manufacturing.tests.test_verified_resume_tx05_postgres import (
    RUN_A,stage_first,claim,apply_tx05,fail,snap
)

pytestmark=pytest.mark.skipif(not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
                              reason="requires disposable PostgreSQL+pgvector")

@pytest.fixture
def ready(db):
    with db.cursor() as c:
        c.execute(
            "TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
            "arbw.article,arbw.sync_run,arbw.embedding_condition "
            "RESTART IDENTITY CASCADE"
        )
    a,g=stage_first(db)
    _,token,_,_,_=claim(db)[0]
    assert apply_tx05(db,a,token,g)==[(str(g),"PH-3",2)]
    with db.cursor() as c:
        c.execute(
          "INSERT INTO arbw.embedding_condition("
          "provider_code,model_id,model_revision,dimensions,lifecycle_state)"
          " VALUES ('synthetic','synthetic-tx07','v1',3,'ACTIVE') "
          "RETURNING condition_id"
        )
        condition=c.fetchone()[0]
        c.execute(
            "SELECT * FROM arbw.commit_tx06_embeddings(%s,%s,%s,%s,%s,"
            "'synthetic','synthetic-tx07','v1',%s)",
            (RUN_A,a,uuid.UUID(token),g,condition,json.dumps([
                dict(chunk_index=0,embedding=[0.2,0.3,0.4]),
                dict(chunk_index=1,embedding=[0.1,0.4,0.3]),
            ])),
        )
        assert c.fetchall()==[(str(g),"PH-4",2)]
    return db,a,g,token,condition

def publish(ready,doc=None,token=None,run=RUN_A):
    db,a,g,lease,_=ready
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.publish_tx07_verified(%s,%s,%s,%s,%s)",
            (run,a,uuid.UUID(token or lease),g,
             json.dumps(snap() if doc is None else doc))
        )
        return c.fetchall()

def test_tx07_publishes_only_complete_fresh_verified_generation(ready):
    db,a,g,token,_=ready
    with db.cursor() as c:
        c.execute(
            "INSERT INTO arbw.search_suppression("
            "article_id,reason_code,execution_id)"
            " VALUES (%s,'existing_out_of_scope',%s)",
            (a,RUN_A)
        )
    assert publish(ready)==[(str(a),str(g),"UPDATED")]
    with db.cursor() as c:
        c.execute(
            "SELECT current_generation_id,baseline_exists,baseline_post_type,"
            "baseline_status,last_synced_at FROM arbw.article WHERE article_id=%s",
            (a,)
        )
        current,exists,kind,status,synced=c.fetchone()
        assert (current,exists,kind,status)==(g,True,"post","publish")
        assert synced is not None
        c.execute(
            "SELECT state_code,phase_code,publication_code "
            "FROM arbw.article_state WHERE article_id=%s", (a,)
        )
        assert c.fetchone()==("ST-03",None,"PUB-02")
        c.execute("SELECT published_at FROM arbw.generation WHERE generation_id=%s",(g,))
        assert c.fetchone()[0] is not None
        c.execute("SELECT count(*) FROM arbw.article_lock")
        assert c.fetchone()==(0,)
        c.execute("SELECT count(*) FROM arbw.search_suppression")
        assert c.fetchone()==(0,)
        c.execute("SELECT count(*) FROM arbw.event_log WHERE event_code='generation_published'")
        assert c.fetchone()==(1,)

@pytest.mark.parametrize("mutation",[
    lambda x:x["article"].update({"post_content":"<p>Changed since embedding</p>"}),
    lambda x:x["article"].update({"post_title":"New WordPress title"}),
    lambda x:x["article"].update({"url":"https://example.org/new"}),
    lambda x:x["article"].update({"category_ids":["3"]}),
    lambda x:x["article"].update({"post_modified_gmt":"2026-10-21 00:00:01"}),
    lambda x:x.update({"wp_post_id":"43"}),
    lambda x:x.update({"request_id":"22222222-2222-4222-8222-222222222222"}),
    lambda x:x.update({"recheck_status":"out_of_scope"}),
])
def test_changed_or_uncorrelated_wp_recheck_preserves_old_publication_and_lease(
    ready,mutation
):
    db,a,g,lease,_=ready
    fresh=snap()
    mutation(fresh)
    with pytest.raises(psycopg.Error):
        publish(ready,doc=fresh)
    with db.cursor() as c:
        c.execute("SELECT current_generation_id FROM arbw.article WHERE article_id=%s",(a,))
        assert c.fetchone()==(None,)
        c.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert c.fetchone()==("ST-02","PH-4")
        c.execute("SELECT published_at FROM arbw.generation WHERE generation_id=%s",(g,))
        assert c.fetchone()==(None,)
        c.execute("SELECT owner_token FROM arbw.article_lock")
        assert c.fetchone()==(uuid.UUID(lease),)
    fail(db,a,lease,error="ERR-06")


def test_wrong_owner_and_duplicate_publish_are_rejected(ready):
    db,a,g,lease,_=ready
    with pytest.raises(psycopg.Error):
        publish(ready,token=str(uuid.uuid4()))
    assert publish(ready)==[(str(a),str(g),"UPDATED")]
    with pytest.raises(psycopg.Error):
        publish(ready)
    with db.cursor() as c:
        c.execute("SELECT count(*) FROM arbw.generation WHERE published_at IS NOT NULL")
        assert c.fetchone()==(1,)
        c.execute("SELECT count(*) FROM arbw.event_log WHERE event_code='generation_published'")
        assert c.fetchone()==(1,)


def test_strict_fresh_payload_and_complete_vectors_required(ready):
    db,a,g,lease,_=ready
    with db.cursor() as c:
        c.execute("DELETE FROM arbw.chunk_embedding WHERE chunk_id=("
                  "SELECT chunk_id FROM arbw.chunk WHERE generation_id=%s "
                  "ORDER BY chunk_index LIMIT 1)", (g,))
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX07_EMBEDDINGS_INCOMPLETE"):
        publish(ready)
    with db.cursor() as c:
        c.execute("SELECT current_generation_id FROM arbw.article WHERE article_id=%s",(a,))
        assert c.fetchone()==(None,)
    fail(db,a,lease,error="ERR-06")


def test_tx07_versioned_source_acl_and_duplicate_migration(db):
    expected=render()
    m=re.search(r"VALUES \('0007_tx07_publication','([0-9a-f]{64})'\)",expected)
    assert m
    with db.cursor() as c:
        c.execute("SELECT source_sha256 FROM arbw.schema_migration "
                  "WHERE migration_id='0007_tx07_publication'")
        assert c.fetchone()==(m.group(1),)
        c.execute("SELECT count(*) FROM arbw.schema_migration")
        assert c.fetchone()[0] >= 9
        sig="arbw.publish_tx07_verified(uuid,bigint,uuid,bigint,jsonb)"
        for role,allowed in (("db_sync",True),("db_search",False),("db_monitor",False)):
            c.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')",(role,sig))
            assert c.fetchone()==(allowed,)
        c.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException,
                               match="ARBW_TX07_MIGRATION_ALREADY_APPLIED"):
                c.execute(render(),prepare=False)
            c.execute("ROLLBACK")
        finally:
            c.execute("RESET ROLE")
