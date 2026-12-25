"""TX-03/05 on real PostgreSQL+pgvector with migrations 0001-0009: verified reuse and atomic PH-3.

No live WordPress/embedding service or production DB is used. The synthetic
chunks test database transaction semantics, NOT approved CHUNK_SIZE/OVERLAP.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid

import psycopg
import pytest

from manufacturing.migrations.render_resume_tx05 import render

pytestmark = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="requires isolated pgvector PostgreSQL",
)
RUN_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
RUN_B = uuid.UUID("22222222-2222-4222-8222-222222222222")
RUN_C = uuid.UUID("33333333-3333-4333-8333-333333333333")


@pytest.fixture
def db_clean(db):
    with db.cursor() as c:
        c.execute(
            "TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
            " arbw.article,arbw.sync_run RESTART IDENTITY CASCADE"
        )
    return db


def create_run(db, run=RUN_A):
    with db.cursor() as c:
        c.execute(
            "INSERT INTO arbw.sync_run(execution_id,trigger_type,mode) "
            "VALUES (%s,'manual','normal')", (run,)
        )


def snap(run=RUN_A, wp="42"):
    return {
        "request_id": str(run),
        "wp_post_id": wp,
        "recheck_status": "in_scope",
        "article": {
            "post_modified_gmt": "2026-10-21 00:00:00",
            "post_date_gmt": "2026-10-20 00:00:00",
            "post_title": "Synthetic article",
            "post_content": "<p>Saved first-generation body</p>",
            "url": "https://example.org/42",
            "category_ids": ["3", "5"],
            "tag_ids": ["9"],
        },
    }


def stage_first(db, run=RUN_A, wp=42):
    create_run(db, run)
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,%s)", (run,wp))
        a,token,status=c.fetchone()
        assert status=="READY"
        c.execute(
            "SELECT * FROM arbw.finish_if02_article(%s,%s,%s,'in_scope',%s)",
            (run,int(a),uuid.UUID(token),json.dumps(snap(run,str(wp)))),
        )
        art,outcome,generation=c.fetchone()
        assert outcome=="DEFERRED" and art==a
        return int(a),int(generation)


def claim(db, run=RUN_A, wp=42, snapshot=None):
    doc=snap(run,str(wp)) if snapshot is None else snapshot
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.resume_if02_generation(%s,1,%s,%s)",
            (run,wp,json.dumps(doc) if doc is not None else None),
        )
        return c.fetchall()


def fail(db, a, token, run=RUN_A, error="ERR-04"):
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.fail_owned_work_article(%s,%s,%s,%s)",
            (run,a,uuid.UUID(token),error),
        )
        return c.fetchall()


def final_run(db, run=RUN_A):
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.finish_sync_run_guarded("
            "%s,'FAILURE',1,0,0,1,0)", (run,),
        )
        assert len(c.fetchall())==1


def chunks():
    return [
        {"chunk_index":0,"start_offset":0,"end_offset":3,"chunk_text":"abc"},
        {"chunk_index":1,"start_offset":2,"end_offset":5,"chunk_text":"cde"},
    ]


def apply_tx05(db, a,token,g, normalized="abcde",items=None,run=RUN_A):
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM arbw.commit_tx05_chunks(%s,%s,%s,%s,%s,%s)",
            (run,a,uuid.UUID(token),g,normalized,
             json.dumps(chunks() if items is None else items)),
        )
        return c.fetchall()


def test_same_running_execution_can_reclaim_exact_ph2_generation(db_clean):
    a,g=stage_first(db_clean)
    rows=claim(db_clean)
    assert len(rows)==1
    assert rows[0][0]==str(a)
    assert rows[0][2]==str(g)
    assert rows[0][3:] == ("PH-2","READY")
    token=rows[0][1]
    assert uuid.UUID(token)
    with db_clean.cursor() as c:
        c.execute(
            "SELECT state_code,phase_code,last_execution_id,version "
            "FROM arbw.article_state WHERE article_id=%s", (a,)
        )
        assert c.fetchone()==("ST-02","PH-2",RUN_A,1)
        c.execute("SELECT COUNT(*) FROM arbw.generation")
        assert c.fetchone()==(1,)
        c.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert c.fetchone()==(RUN_A,uuid.UUID(token))
    assert fail(db_clean,a,token)==[(str(a),"PH-2","FAILED")]


def test_failed_work_recovers_same_generation_with_latest_snapshot(db_clean):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    assert fail(db_clean,a,token)==[(str(a),"PH-2","FAILED")]
    with db_clean.cursor() as c:
        c.execute(
            "SELECT state_code,phase_code,failed_phase_code,last_error_id "
            "FROM arbw.article_state WHERE article_id=%s", (a,),
        )
        assert c.fetchone()==("ST-04","PH-2","PH-2","ERR-04")
    final_run(db_clean)
    create_run(db_clean,RUN_B)
    found=claim(db_clean,RUN_B)[0]
    assert found[0]==str(a) and found[2]==str(g)
    assert found[3:] == ("PH-2","READY")
    with db_clean.cursor() as c:
        c.execute(
            "SELECT state_code,phase_code,failed_phase_code,last_execution_id,"
            " last_error_id,version FROM arbw.article_state WHERE article_id=%s",
            (a,),
        )
        assert c.fetchone()==("ST-02","PH-2",None,RUN_B,None,4)
        c.execute(
            "SELECT created_by_execution_id FROM arbw.generation WHERE generation_id=%s",
            (g,),
        )
        assert c.fetchone()==(RUN_A,)
        c.execute("SELECT COUNT(*) FROM arbw.generation")
        assert c.fetchone()==(1,)
    fail(db_clean,a,found[1],RUN_B)


def test_tx05_saves_exact_chunk_geometry_and_advances_only_to_ph3(db_clean):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    assert apply_tx05(db_clean,a,token,g)==[(str(g),"PH-3",2)]
    with db_clean.cursor() as c:
        c.execute(
            "SELECT chunk_index,start_offset,end_offset,chunk_text,chunk_sha256 "
            "FROM arbw.chunk ORDER BY chunk_index"
        )
        assert c.fetchall()==[
            (0,0,3,"abc",hashlib.sha256(b"abc").hexdigest()),
            (1,2,5,"cde",hashlib.sha256(b"cde").hexdigest()),
        ]
        c.execute(
            "SELECT normalized_char_count,normalized_sha256,expected_chunk_count,"
            " published_at FROM arbw.generation WHERE generation_id=%s", (g,),
        )
        assert c.fetchone()==(
            5,hashlib.sha256(b"abcde").hexdigest(),2,None,
        )
        c.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert c.fetchone()==("ST-02","PH-3")
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone()==(1,)
        c.execute("SELECT COUNT(*) FROM arbw.search_suppression")
        assert c.fetchone()==(0,)
        c.execute(
            "SELECT count(*) FROM arbw.article WHERE current_generation_id IS NOT NULL"
        )
        assert c.fetchone()==(0,)
    assert fail(db_clean,a,token,error="ERR-05")==[(str(a),"PH-3","FAILED")]
    with db_clean.cursor() as c:
        c.execute("SELECT state_code,phase_code,failed_phase_code FROM arbw.article_state")
        assert c.fetchone()==("ST-04","PH-3","PH-3")
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone()==(0,)


@pytest.mark.parametrize("which",[
    lambda s: s["article"].update({"post_content":"stale-copy"}),
    lambda s: s["article"].update({"post_modified_gmt":"2026-10-21 00:00:01"}),
    lambda s: s["article"].update({"category_ids":["99"]}),
    lambda s: s["article"].update({"tag_ids":[]}),
    lambda s: s["article"].update({"url":"https://example.org/modified"}),
    lambda s: s["article"].update({"post_title":"other"}),
    lambda s: s.update({"wp_post_id":"43"}),
    lambda s: s.update({"request_id":str(RUN_C)}),
    lambda s: s["article"].pop("post_content"),
    lambda s: s["article"].update({"post_content":None}),
])
def test_changed_or_malformed_wp_cannot_resume_stale_body(db_clean,which):
    a,g=stage_first(db_clean)
    doc=snap()
    which(doc)
    with pytest.raises(psycopg.errors.RaiseException):
        claim(db_clean,snapshot=doc)
    with db_clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone()==(0,)
        c.execute("SELECT COUNT(*) FROM arbw.generation WHERE published_at IS NULL")
        assert c.fetchone()==(1,)
        c.execute("SELECT COUNT(*) FROM arbw.chunk")
        assert c.fetchone()==(0,)
        c.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert c.fetchone()==("ST-02","PH-2")


def test_prior_st02_cannot_be_auto_claimed_by_new_run_without_stalled_gate(db_clean):
    a,g=stage_first(db_clean)
    final_run(db_clean)
    create_run(db_clean,RUN_B)
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_RESUME_ST02_RECOVERY_NOT_APPROVED"):
        claim(db_clean,RUN_B)
    with db_clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone()==(0,)


def test_previous_execution_must_be_terminal_before_failed_state_resume(db_clean):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    fail(db_clean,a,token)
    create_run(db_clean,RUN_B)
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_RESUME_PREVIOUS_OWNER_ACTIVE"):
        claim(db_clean,RUN_B)
    final_run(db_clean)
    _,newtoken,_,_,_=claim(db_clean,RUN_B)[0]
    fail(db_clean,a,newtoken,RUN_B)


def test_other_live_owner_is_skipped_without_leaking_owner_token(db_clean):
    a,g=stage_first(db_clean)
    # The same run can request an article more than once; once the first
    # call owns it, a second call may only SKIP.
    first=claim(db_clean)[0]
    with psycopg.connect(os.environ["ARBW_TEST_POSTGRES_DSN"],
                         autocommit=True,prepare_threshold=None) as other:
        duplicate=claim(other)[0]
        assert duplicate==(str(a),None,None,None,"SKIPPED")
    with db_clean.cursor() as c:
        c.execute("SELECT owner_token FROM arbw.article_lock")
        assert c.fetchone()==(uuid.UUID(first[1]),)
        c.execute("SELECT event_code,safe_detail FROM arbw.event_log")
        assert c.fetchone()==("lock_skipped",{})
    fail(db_clean,a,first[1])


def test_corrupted_saved_work_cannot_be_reused(db_clean):
    a,g=stage_first(db_clean)
    with db_clean.cursor() as c:
        c.execute(
            "UPDATE arbw.generation_work SET raw_body='changed-without-digest' "
            "WHERE generation_id=%s", (g,),
        )
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_RESUME_WORK_INVALID"):
        claim(db_clean)
    with db_clean.cursor() as c:
        c.execute("SELECT count(*) FROM arbw.article_lock")
        assert c.fetchone()==(0,)


@pytest.mark.parametrize("wrong",[
    [{"chunk_index":0,"start_offset":0,"end_offset":2,"chunk_text":"ab"}],
    [{"chunk_index":1,"start_offset":0,"end_offset":5,"chunk_text":"abcde"}],
    [{"chunk_index":0,"start_offset":1,"end_offset":5,"chunk_text":"bcde"}],
    [{"chunk_index":0,"start_offset":0,"end_offset":5,"chunk_text":"wrong"}],
    [{"chunk_index":0,"start_offset":0,"end_offset":5,"chunk_text":"abcde"},
     {"chunk_index":1,"start_offset":4,"end_offset":5,"chunk_text":"e"}],
    [{"chunk_index":0,"start_offset":0,"end_offset":2,"chunk_text":"ab"},
     {"chunk_index":1,"start_offset":3,"end_offset":5,"chunk_text":"de"}],
    [{"chunk_index":0,"start_offset":0,"end_offset":5,"chunk_text":None}],
])
def test_bad_chunk_geometry_rolls_back_without_partial_chunk_or_phase(db_clean,wrong):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    with pytest.raises((psycopg.errors.RaiseException,
                        psycopg.errors.NotNullViolation,ValueError)):
        apply_tx05(db_clean,a,token,g,items=wrong)
    with db_clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.chunk")
        assert c.fetchone()==(0,)
        c.execute("SELECT normalized_sha256,expected_chunk_count FROM arbw.generation")
        assert c.fetchone()==(None,None)
        c.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert c.fetchone()==("ST-02","PH-2")
        c.execute("SELECT owner_token FROM arbw.article_lock")
        assert c.fetchone()==(uuid.UUID(token),)
    fail(db_clean,a,token)


def test_tx05_owner_and_idempotence_gate(db_clean):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_TX05_NOT_OWNER"):
        apply_tx05(db_clean,a,str(uuid.uuid4()),g)
    apply_tx05(db_clean,a,token,g)
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_TX05_NOT_PH2"):
        apply_tx05(db_clean,a,token,g)
    with db_clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.chunk")
        assert c.fetchone()==(2,)
    fail(db_clean,a,token,error="ERR-05")


def test_failed_work_requires_safe_code_and_correct_token(db_clean):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_WORK_SAFE_ERROR_ID_REQUIRED"):
        fail(db_clean,a,token,error="unsafe raw error")
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_WORK_NOT_OWNER"):
        fail(db_clean,a,str(uuid.uuid4()))
    with db_clean.cursor() as c:
        c.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert c.fetchone()==(1,)
        c.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert c.fetchone()==("ST-02","PH-2")
    fail(db_clean,a,token)


def test_resume_migration_sha_and_minimal_acl(db):
    rendered=render()
    m=re.search(r"VALUES \('0004_verified_resume_tx05','([0-9a-f]{64})'\)",rendered)
    assert m, "missing SHA in migration"
    with db.cursor() as c:
        c.execute(
            "SELECT source_sha256 FROM arbw.schema_migration "
            "WHERE migration_id='0004_verified_resume_tx05'"
        )
        assert c.fetchone()[0].strip()==m.group(1)
        for func in [
            "arbw.resume_if02_generation(uuid,bigint,bigint,jsonb)",
            "arbw.commit_tx05_chunks(uuid,bigint,uuid,bigint,text,jsonb)",
            "arbw.fail_owned_work_article(uuid,bigint,uuid,text)",
        ]:
            for role,expected in [
                ("db_sync",True),("db_search",False),
                ("db_monitor",False),("db_backup",False),
            ]:
                c.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')",(role,func))
                assert c.fetchone()==(expected,)
        c.execute("SELECT COUNT(*) FROM arbw.schema_migration")
        assert c.fetchone()[0] >= 9


def test_db_sync_can_resume_commit_and_fail_but_db_search_cannot(db_clean):
    a,g=stage_first(db_clean)
    with db_clean.cursor() as cur:
        cur.execute("SET ROLE db_sync")
        try:
            cur.execute(
                "SELECT * FROM arbw.resume_if02_generation(%s,1,%s,%s)",
                (RUN_A,42,json.dumps(snap())),
            )
            claimed=cur.fetchone()
            assert claimed[0]==str(a) and claimed[2]==str(g)
            cur.execute(
                "SELECT * FROM arbw.commit_tx05_chunks(%s,%s,%s,%s,%s,%s)",
                (RUN_A,a,uuid.UUID(claimed[1]),g,"abcde",json.dumps(chunks())),
            )
            assert cur.fetchall()==[(str(g),"PH-3",2)]
            cur.execute(
                "SELECT * FROM arbw.fail_owned_work_article(%s,%s,%s,%s)",
                (RUN_A,a,uuid.UUID(claimed[1]),"ERR-05"),
            )
            assert cur.fetchall()==[(str(a),"PH-3","FAILED")]
        finally:
            cur.execute("RESET ROLE")
        cur.execute("SET ROLE db_search")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute(
                    "SELECT * FROM arbw.resume_if02_generation(%s,1,%s,%s)",
                    (RUN_A,42,json.dumps(snap())),
                )
        finally:
            cur.execute("RESET ROLE")
    with db_clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)


def test_tx05_failure_after_first_chunk_rolls_back_entire_storage(db_clean):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    with db_clean.cursor() as cur:
        cur.execute("""
            CREATE FUNCTION arbw.fixture_reject_second_chunk()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.chunk_index=1 THEN
                    RAISE EXCEPTION 'synthetic second chunk insert failure';
                END IF;
                RETURN NEW;
            END; $$
        """)
        cur.execute("""
            CREATE TRIGGER fixture_reject_second_chunk
            BEFORE INSERT ON arbw.chunk
            FOR EACH ROW EXECUTE FUNCTION arbw.fixture_reject_second_chunk()
        """)
    try:
        with pytest.raises(psycopg.errors.RaiseException):
            apply_tx05(db_clean,a,token,g)
        with db_clean.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM arbw.chunk")
            assert cur.fetchone()==(0,)
            cur.execute("SELECT normalized_char_count,expected_chunk_count FROM arbw.generation")
            assert cur.fetchone()==(None,None)
            cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
            assert cur.fetchone()==("ST-02","PH-2")
            cur.execute("SELECT owner_token FROM arbw.article_lock")
            assert cur.fetchone()==(uuid.UUID(token),)
    finally:
        with db_clean.cursor() as cur:
            cur.execute("DROP TRIGGER fixture_reject_second_chunk ON arbw.chunk")
            cur.execute("DROP FUNCTION arbw.fixture_reject_second_chunk()")
        fail(db_clean,a,token)


def test_ineligible_recovery_phase_never_steals_ph3_work(db_clean):
    a,g=stage_first(db_clean)
    _,token,_,_,_=claim(db_clean)[0]
    apply_tx05(db_clean,a,token,g)
    fail(db_clean,a,token,error="ERR-05")
    final_run(db_clean)
    create_run(db_clean,RUN_B)
    with pytest.raises(psycopg.errors.RaiseException,match="ARBW_RESUME_PHASE_NOT_ELIGIBLE"):
        claim(db_clean,RUN_B)
    with db_clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.chunk")
        assert cur.fetchone()==(2,)
        cur.execute("SELECT state_code,phase_code,failed_phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-04","PH-3","PH-3")
        cur.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)
