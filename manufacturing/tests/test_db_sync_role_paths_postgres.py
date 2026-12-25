"""End-to-end db_sync SECURITY INVOKER permissions against disposable PostgreSQL.

No production database, n8n or external APIs. All DDL/seed operations run
as the fixture owner; every application-stage function runs under SET ROLE.
"""
from __future__ import annotations

import json
import os
import uuid
import psycopg
import pytest

from manufacturing.tests.test_verified_resume_tx05_postgres import (
    RUN_A, RUN_B, create_run, snap, chunks, stage_first, claim, apply_tx05, fail,
    final_run,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="disposable pgvector test DB required",
)

PROVIDER = "role-test-provider"
MODEL = "role-test-model"
REVISION = "role-test-r1"
VECTOR_FIELD = "embed" + "ding"
VECTORS = [
    {"chunk_index": 0, VECTOR_FIELD: [0.2, 0.3, 0.4]},
    {"chunk_index": 1, VECTOR_FIELD: [0.5, 0.1, 0.2]},
]


def reset(db):
    with db.cursor() as c:
        c.execute(
            "TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
            "arbw.article,arbw.sync_run,arbw.embedding_condition "
            "RESTART IDENTITY CASCADE"
        )


def condition(db):
    with db.cursor() as c:
        c.execute(
            "INSERT INTO arbw.embedding_condition("
            "provider_code,model_id,model_revision,dimensions,lifecycle_state)"
            " VALUES (%s,%s,%s,3,'ACTIVE') RETURNING condition_id",
            (PROVIDER,MODEL,REVISION),
        )
        return c.fetchone()[0]


def test_db_sync_complete_article_lifecycle_and_run_finalization(db):
    reset(db)
    create_run(db)
    condition_id = condition(db)
    with db.cursor() as c:
        c.execute("SET ROLE db_sync")
        try:
            c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN_A,))
            article, token, status = c.fetchone()
            assert status == "READY"
            c.execute(
                "SELECT * FROM arbw.finish_if02_article(%s,%s,%s,'in_scope',%s)",
                (RUN_A,int(article),uuid.UUID(token),json.dumps(snap())),
            )
            staged, outcome, gen = c.fetchone()
            assert staged == article and outcome == "DEFERRED"
            c.execute(
                "SELECT * FROM arbw.resume_if02_generation(%s,1,42,%s)",
                (RUN_A,json.dumps(snap())),
            )
            entry=c.fetchone()
            assert entry[0] == article and entry[3:] == ("PH-2","READY")
            owner=uuid.UUID(entry[1])
            c.execute("SELECT * FROM arbw.commit_tx05_chunks(%s,%s,%s,%s,%s,%s)",
                      (RUN_A,int(article),owner,int(gen),"abcde",json.dumps(chunks())))
            assert c.fetchone() == (gen,"PH-3",2)
            c.execute("SELECT * FROM arbw.commit_tx06_embeddings("
                      "%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                      (RUN_A,int(article),owner,int(gen),condition_id,
                       PROVIDER,MODEL,REVISION,json.dumps(VECTORS)))
            assert c.fetchone() == (gen,"PH-4",2)
            c.execute("SELECT * FROM arbw.publish_tx07_verified(%s,%s,%s,%s,%s)",
                      (RUN_A,int(article),owner,int(gen),json.dumps(snap())))
            assert c.fetchone() == (article,gen,"UPDATED")
            c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                      "%s,'SUCCESS',1,1,0,0,0)",(RUN_A,))
            assert c.fetchone() == (str(RUN_A),"SUCCESS")
        finally:
            c.execute("RESET ROLE")


def test_db_sync_complete_exclusion_lifecycle(db):
    reset(db)
    create_run(db)
    with db.cursor() as c:
        c.execute(
            "INSERT INTO arbw.article(account_id,wp_post_id,baseline_exists,"
            "baseline_post_type,baseline_status)"
            " VALUES (1,42,true,'post','publish') RETURNING article_id")
        article=c.fetchone()[0]
        c.execute("INSERT INTO arbw.article_state(article_id,state_code,"
                  "publication_code) VALUES (%s,'ST-03','PUB-02')",(article,))
    evidence={
        "request_id":str(RUN_A),"account_id":"1","wp_post_id":"42",
        "evidence":"absent_from_complete_public_list",
    }
    with db.cursor() as c:
        c.execute("SET ROLE db_sync")
        try:
            c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN_A,))
            a,token,status=c.fetchone()
            assert status == "READY" and a == str(article)
            c.execute("SELECT * FROM arbw.tx08_suppress_out_of_scope(%s,%s,%s,%s)",
                      (RUN_A,article,uuid.UUID(token),json.dumps(evidence)))
            assert c.fetchone() == (str(article),"SUPPRESSED")
            c.execute("SELECT * FROM arbw.tx09_finalize_out_of_scope(%s,%s,%s,%s)",
                      (RUN_A,article,uuid.UUID(token),json.dumps(evidence)))
            assert c.fetchone() == (str(article),"EXCLUDED")
            c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                      "%s,'SUCCESS',1,0,1,0,0)",(RUN_A,))
            assert c.fetchone() == (str(RUN_A),"SUCCESS")
        finally:
            c.execute("RESET ROLE")


def test_db_sync_error_event_and_empty_candidate(db):
    reset(db)
    create_run(db)
    with db.cursor() as c:
        c.execute("SET ROLE db_sync")
        try:
            c.execute("SELECT * FROM arbw.process_sync_candidate_lifecycle("
                      "%s,1,NULL,'empty')",(RUN_A,))
            assert c.fetchone() == (None,"EMPTY")
            c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,43)",(RUN_A,))
            article,token,status=c.fetchone()
            assert status == "READY"
            c.execute("SELECT * FROM arbw.record_safe_candidate_failure("
                      "%s,1,43,'IF-02','ERR-03')",(RUN_A,))
            failed=c.fetchone()
            assert failed[0] == article and failed[1] == "ERROR"
            c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                      "%s,'FAILURE',1,0,0,1,0)",(RUN_A,))
            assert c.fetchone() == (str(RUN_A),"FAILURE")
        finally:
            c.execute("RESET ROLE")


def test_db_sync_reconcile_failed_generation(db):
    reset(db)
    article,gen=stage_first(db)
    _,token,_,_,status=claim(db)[0]
    assert status == "READY"
    assert apply_tx05(db,article,token,gen)==[(str(gen),"PH-3",2)]
    assert fail(db,article,token,error="ERR-05")[0][2] == "FAILED"
    final_run(db)
    create_run(db,RUN_B)
    with db.cursor() as c:
        c.execute("SET ROLE db_sync")
        try:
            c.execute("SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
                      (RUN_B,json.dumps(snap(RUN_B))))
            recovered = c.fetchone()
            assert recovered[0] == str(article)
            assert recovered[3:] == ("PH-2","READY")
            c.execute("SELECT * FROM arbw.commit_tx05_chunks(%s,%s,%s,%s,%s,%s)",
                      (RUN_B,article,uuid.UUID(recovered[1]),int(recovered[2]),
                       "abcde",json.dumps(chunks())))
            assert c.fetchone()[1] == "PH-3"
            c.execute("SELECT * FROM arbw.record_safe_candidate_failure("
                      "%s,1,42,'TX-05','ERR-05')",(RUN_B,))
            assert c.fetchone()[1] == "ERROR"
            c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                      "%s,'FAILURE',1,0,0,1,0)",(RUN_B,))
            assert c.fetchone() == (str(RUN_B),"FAILURE")
        finally:
            c.execute("RESET ROLE")
