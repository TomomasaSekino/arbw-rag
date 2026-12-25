"""Migration 0012: D1 failed-generation restart, D2 complete-list exclusion.
Uses disposable PostgreSQL with synthetic vectors; never external systems.
"""
from __future__ import annotations
import json
import os
import re
import uuid
import psycopg
import pytest

from manufacturing.migrations.render_retry_public_list import render
from manufacturing.tests.test_verified_resume_tx05_postgres import (
    RUN_A, RUN_B, RUN_C, create_run, stage_first, claim,
    apply_tx05, snap, final_run,
)

VECTOR_FIELD="embed"+"ding"

pytestmark=pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="isolated PostgreSQL+pgvector required",
)

def new_doc(run, body="<p>Updated body</p>"):
    result=snap(run)
    result["article"]["post_modified_gmt"]="2026-11-12 01:02:03"
    result["article"]["post_content"]=body
    return result

def prepare_published_then_failed_ph3(db):
    with db.cursor() as c:
        c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                  "arbw.article,arbw.sync_run,arbw.embedding_condition "
                  "RESTART IDENTITY CASCADE")
    article,old=stage_first(db)
    _,token,_,_,_=claim(db)[0]
    assert apply_tx05(db,article,token,old)==[(str(old),"PH-3",2)]
    with db.cursor() as c:
        c.execute(
            "INSERT INTO arbw.embedding_condition "
            "(provider_code,model_id,model_revision,dimensions,lifecycle_state) "
            "VALUES ('synthetic','synthetic-0012','v1',3,'ACTIVE') "
            "RETURNING condition_id"
        )
        condition=c.fetchone()[0]
    publish_vectors(db,RUN_A,article,token,old,condition)
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.publish_tx07_verified(%s,%s,%s,%s,%s)",
            (RUN_A,article,uuid.UUID(token),old,json.dumps(snap(RUN_A)))
        )
        assert c.fetchone()==(str(article),str(old),"UPDATED")
    create_run(db,RUN_B)
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN_B,))
        a,lease,status=c.fetchone()
        assert (int(a),status)==(article,"READY")
        c.execute(
            "SELECT * FROM arbw.finish_if02_article(%s,%s,%s,'in_scope',%s)",
            (RUN_B,article,uuid.UUID(lease),json.dumps(new_doc(RUN_B)))
        )
        _,status,generation=c.fetchone()
        assert status=="DEFERRED"
        assert int(generation)!=old
    _,token2,g,phase,status=claim(db,RUN_B,snapshot=new_doc(RUN_B))[0]
    assert status=="READY" and phase=="PH-2"
    assert apply_tx05(db,article,token2,int(g),run=RUN_B)==[(g,"PH-3",2)]
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.record_safe_candidate_failure("
            "%s,1,42,'TX-06','ERR-06')",(RUN_B,)
        )
        assert c.fetchone()[1]=="ERROR"
        c.execute(
            "SELECT state_code,phase_code,failed_phase_code "
            "FROM arbw.article_state WHERE article_id=%s",(article,)
        )
        assert c.fetchone()==("ST-04","PH-3","PH-3")
        c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                  "%s,'FAILURE',1,0,0,1,0)",(RUN_B,))
        assert c.fetchone()[1]=="FAILURE"
    return article,old,int(g),condition

def publish_vectors(db,run,article,token,generation,condition):
    vectors=[
        {"chunk_index":0,VECTOR_FIELD:[0.2,0.3,0.4]},
        {"chunk_index":1,VECTOR_FIELD:[0.5,0.1,0.2]},
    ]
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.commit_tx06_embeddings("
            "%s,%s,%s,%s,%s,'synthetic','synthetic-0012','v1',%s)",
            (run,article,uuid.UUID(token),generation,condition,json.dumps(vectors))
        )
        assert c.fetchone()==(str(generation),"PH-4",2)

def test_ph3_failure_is_retried_next_day_and_old_generation_survives(db):
    article,old,abandoned,condition=prepare_published_then_failed_ph3(db)
    create_run(db,RUN_C)
    doc=new_doc(RUN_C)
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
            (RUN_C,json.dumps(doc))
        )
        a,token,g,phase,status=c.fetchone()
        assert (int(a),phase,status)==(article,"PH-2","READY")
        next_gen=int(g)
        assert next_gen not in (old,abandoned)
        c.execute(
            "SELECT generation_id,published_at FROM arbw.generation "
            "WHERE article_id=%s ORDER BY generation_id",(article,)
        )
        generations=c.fetchall()
        assert [x[0] for x in generations]==[old,next_gen]
        assert generations[0][1] is not None
        assert generations[1][1] is None
        c.execute("SELECT count(*) FROM arbw.chunk WHERE generation_id=%s",
                  (abandoned,))
        assert c.fetchone()==(0,)
    assert apply_tx05(db,article,token,next_gen,run=RUN_C)==[(str(next_gen),"PH-3",2)]
    publish_vectors(db,RUN_C,article,token,next_gen,condition)
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.publish_tx07_verified(%s,%s,%s,%s,%s)",
            (RUN_C,article,uuid.UUID(token),next_gen,json.dumps(doc))
        )
        assert c.fetchone()==(str(article),str(next_gen),"UPDATED")
        c.execute("SELECT current_generation_id FROM arbw.article "
                  "WHERE article_id=%s",(article,))
        assert c.fetchone()==(next_gen,)
        c.execute("SELECT count(*) FROM arbw.generation "
                  "WHERE generation_id=%s AND published_at IS NOT NULL",(old,))
        assert c.fetchone()==(1,)
        c.execute("SELECT state_code,phase_code FROM arbw.article_state "
                  "WHERE article_id=%s",(article,))
        assert c.fetchone()==("ST-03",None)

def test_ph4_publish_failure_is_rebuilt_from_ph1_and_publishes_next_run(db):
    # TX07 fails after successful TX06; migration 0012 must discard ONLY the
    # failed unpublished generation and rebuild from a new IF02 snapshot.
    article, old, abandoned, condition = prepare_published_then_failed_ph3(db)
    create_run(db, RUN_C)
    fresh = new_doc(RUN_C, "<p>Third generation after TX07 failure</p>")
    # First recover the earlier PH-3 failure so that RUN_C has new PH-2 work.
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
                  (RUN_C, json.dumps(fresh)))
        _, token, generation, phase, status = c.fetchone()
        assert (phase, status) == ("PH-2", "READY")
        failed = int(generation)
    assert apply_tx05(db, article, token, failed, run=RUN_C) == [
        (str(failed), "PH-3", 2)]
    publish_vectors(db, RUN_C, article, token, failed, condition)
    # Simulate the TX07 publication HTTP/recheck failure at PH-4.
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.record_safe_candidate_failure("
                  "%s,1,42,'TX-07','ERR-07')", (RUN_C,))
        assert c.fetchone()[1] == "ERROR"
        c.execute("SELECT state_code,phase_code,failed_phase_code FROM "
                  "arbw.article_state WHERE article_id=%s", (article,))
        assert c.fetchone() == ("ST-04", "PH-4", "PH-4")
        c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                  "%s,'FAILURE',1,0,0,1,0)", (RUN_C,))
        assert c.fetchone()[1] == "FAILURE"
        c.execute("SELECT current_generation_id FROM arbw.article "
                  "WHERE article_id=%s", (article,))
        assert c.fetchone() == (old,)
    next_run = uuid.UUID("44444444-4444-4444-8444-444444444444")
    create_run(db, next_run)
    doc = new_doc(next_run, "<p>Fresh source after PH-4 failure</p>")
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
                  (next_run, json.dumps(doc)))
        claimed_article, lease, latest, phase, status = c.fetchone()
        assert (int(claimed_article), phase, status) == (article, "PH-2", "READY")
        latest = int(latest)
        assert latest not in (old, abandoned, failed)
        c.execute("SELECT count(*) FROM arbw.generation WHERE generation_id=%s",
                  (failed,))
        assert c.fetchone() == (0,)
        c.execute("SELECT current_generation_id FROM arbw.article "
                  "WHERE article_id=%s", (article,))
        assert c.fetchone() == (old,)
        c.execute("SELECT count(*) FROM arbw.generation WHERE "
                  "generation_id=%s AND published_at IS NOT NULL", (old,))
        assert c.fetchone() == (1,)
    assert apply_tx05(db, article, lease, latest, run=next_run) == [
        (str(latest), "PH-3", 2)]
    publish_vectors(db, next_run, article, lease, latest, condition)
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.publish_tx07_verified(%s,%s,%s,%s,%s)",
                  (next_run, article, uuid.UUID(lease), latest, json.dumps(doc)))
        assert c.fetchone() == (str(article), str(latest), "UPDATED")
        c.execute("SELECT current_generation_id FROM arbw.article "
                  "WHERE article_id=%s", (article,))
        assert c.fetchone() == (latest,)
        c.execute("SELECT state_code,phase_code FROM arbw.article_state "
                  "WHERE article_id=%s", (article,))
        assert c.fetchone() == ("ST-03", None)
        c.execute("SELECT count(*) FROM arbw.generation WHERE "
                  "generation_id=%s AND published_at IS NOT NULL", (old,))
        assert c.fetchone() == (1,)


def test_ph3_recovery_refuses_live_previous_execution_and_preserves_work(db):
    article,old,abandoned,_=prepare_published_then_failed_ph3(db)
    with db.cursor() as c:
        c.execute(
            "UPDATE arbw.sync_run SET result_code='RUNNING',ended_at=NULL "
            "WHERE execution_id=%s",(RUN_B,)
        )
    create_run(db,RUN_C)
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_RECONCILE_STATE_NOT_ELIGIBLE"):
        with db.cursor() as c:
            c.execute("SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
                      (RUN_C,json.dumps(new_doc(RUN_C))))
    with db.cursor() as c:
        c.execute("SELECT count(*) FROM arbw.generation "
                  "WHERE generation_id IN (%s,%s)",(old,abandoned))
        assert c.fetchone()==(2,)

def test_lock04_reclaim_is_atomic_and_foreign_owner_changes_nothing(db):
    # After PH-2's ordinary release, a failed PH-3 work record may be
    # restarted. A foreign owner's live article_lock must be SKIPPED, never
    # force-released, and old publication/work/state must remain untouched.
    article, old, abandoned, _ = prepare_published_then_failed_ph3(db)
    foreign_token = uuid.uuid4()
    with db.cursor() as c:
        c.execute("INSERT INTO arbw.article_lock "
                  "(article_id,owner_execution_id,owner_token) "
                  "VALUES (%s,%s,%s)", (article,RUN_A,foreign_token))
        c.execute("SELECT state_code,phase_code,failed_phase_code,last_execution_id,"
                  "version FROM arbw.article_state WHERE article_id=%s",
                  (article,))
        before = c.fetchone()
        c.execute("SELECT current_generation_id FROM arbw.article "
                  "WHERE article_id=%s",(article,))
        old_pub = c.fetchone()
        c.execute("SELECT count(*) FROM arbw.generation "
                  "WHERE article_id=%s",(article,))
        before_generations = c.fetchone()
        c.execute("SELECT count(*) FROM arbw.search_suppression "
                  "WHERE article_id=%s",(article,))
        suppression = c.fetchone()
    create_run(db, RUN_C)
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
                  (RUN_C,json.dumps(new_doc(RUN_C))))
        row = c.fetchone()
        assert row == (str(article),None,None,None,"SKIPPED")
        c.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock "
                  "WHERE article_id=%s",(article,))
        assert c.fetchone()==(RUN_A,foreign_token)
        c.execute("SELECT state_code,phase_code,failed_phase_code,last_execution_id,"
                  "version FROM arbw.article_state WHERE article_id=%s",
                  (article,))
        assert c.fetchone()==before
        c.execute("SELECT current_generation_id FROM arbw.article "
                  "WHERE article_id=%s",(article,))
        assert c.fetchone()==old_pub==(old,)
        c.execute("SELECT count(*) FROM arbw.generation WHERE article_id=%s",
                  (article,))
        assert c.fetchone()==before_generations
        c.execute("SELECT count(*) FROM arbw.search_suppression "
                  "WHERE article_id=%s",(article,))
        assert c.fetchone()==suppression
        c.execute("SELECT result_code FROM arbw.event_log WHERE execution_id=%s "
                  "ORDER BY event_id",(RUN_C,))
        assert [x[0] for x in c.fetchall()]==["SKIPPED"]


def test_0012_renderer_acl_and_migration_gate(db):
    rendered=render()
    assert rendered.count("CREATE OR REPLACE FUNCTION arbw.")==3
    assert "0011_multi_site" in rendered
    assert "0012_retry_public_list" in rendered
    assert "__INSTALL_0012__" not in rendered
    assert "__SOURCE_SHA256_0012__" not in rendered
    digest=re.search(r"VALUES \('0012_retry_public_list','([0-9a-f]{64})'\)",rendered)
    assert digest
    with db.cursor() as c:
        c.execute("SELECT source_sha256 FROM arbw.schema_migration "
                  "WHERE migration_id='0012_retry_public_list'")
        assert c.fetchone()==(digest.group(1),)
        for sig in [
            "arbw.reconcile_if02_generation(uuid,bigint,bigint,jsonb)",
            "arbw.tx08_suppress_out_of_scope(uuid,bigint,uuid,jsonb)",
            "arbw.tx09_finalize_out_of_scope(uuid,bigint,uuid,jsonb)",
        ]:
            for role,allowed in (("db_sync",True),("db_search",False)):
                c.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')",
                          (role,sig))
                assert c.fetchone()==(allowed,)
        c.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException,
                               match="ARBW_0012_ALREADY_APPLIED"):
                c.execute(rendered,prepare=False)
            c.execute("ROLLBACK")
        finally:
            c.execute("RESET ROLE")

def test_ph2_failed_work_is_rebuilt_even_when_snapshot_is_unchanged(db):
    with db.cursor() as c:
        c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                  "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE")
    article,discarded=stage_first(db)
    _,token,_,_,_=claim(db)[0]
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.record_safe_candidate_failure("
            "%s,1,42,'IF-02','ERR-03')",(RUN_A,)
        )
        assert c.fetchone()[1]=="ERROR"
        c.execute(
            "SELECT * FROM arbw.finish_sync_run_guarded("
            "%s,'FAILURE',1,0,0,1,0)",(RUN_A,)
        )
        assert c.fetchone()[1]=="FAILURE"
    create_run(db,RUN_B)
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
                  (RUN_B,json.dumps(snap(RUN_B))))
        row=c.fetchone()
        assert row[4]=="READY" and row[3]=="PH-2"
        new_generation=int(row[2])
        assert new_generation!=discarded
        c.execute("SELECT count(*) FROM arbw.generation WHERE generation_id=%s",
                  (discarded,))
        assert c.fetchone()==(0,)
