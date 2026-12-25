"""Real SQL safe-error terminal tests; disposable PostgreSQL fixture ONLY."""
from __future__ import annotations

import os
import uuid

import psycopg
import pytest

pytestmark=pytest.mark.skipif(not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="never use a production DSN; isolated PG16/pgvector fixture only")

RUN=uuid.UUID("11111111-1111-4111-8111-111111111111")
RUN2=uuid.UUID("22222222-2222-4222-8222-222222222222")

@pytest.fixture
def isolated(db):
    with db.cursor() as cur:
        cur.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                    "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE")
        for ident in (RUN,RUN2):
            cur.execute("INSERT INTO arbw.sync_run(execution_id,trigger_type,mode)"
                        " VALUES (%s,'manual','normal')",(ident,))
    return db

def test_if02_owned_failure_persists_state_event_and_releases_only_owned_lock(isolated):
    with isolated.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN,))
        article,token,outcome=cur.fetchone()
        assert outcome=="READY" and token
        cur.execute("SELECT * FROM arbw.record_safe_candidate_failure"
                    "(%s,1,42,'IF-02','ERR-03')",(RUN,))
        result=cur.fetchone()
        assert result[0]==article and result[1]=="ERROR"
        cur.execute("SELECT state_code,phase_code,failed_phase_code,last_error_id,retry_count "
                    "FROM arbw.article_state WHERE article_id=%s",(article,))
        assert cur.fetchone()==("ST-04","PH-1","PH-1","ERR-03",1)
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT stage,error_id,result_code,safe_detail "
                    "FROM arbw.event_log WHERE event_id=%s",(int(result[2]),))
        assert cur.fetchone()==("IF-02","ERR-03","ERROR",{})

def test_corrupt_article_reference_never_steals_other_execution_owner(isolated):
    with isolated.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN2,))
        article,token,outcome=cur.fetchone()
        assert outcome=="READY"
        cur.execute("SELECT * FROM arbw.record_safe_candidate_failure"
                    "(%s,1,42,'IF-02','ERR-03')",(RUN,))
        row=cur.fetchone()
        assert row[1]=="ERROR"
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(RUN2,uuid.UUID(token))
        cur.execute("SELECT state_code FROM arbw.article_state WHERE article_id=%s",
                    (article,))
        assert cur.fetchone()==("ST-01",)

def test_missing_lineage_recovers_only_unique_owned_lock(isolated):
    with isolated.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,99)",(RUN,))
        article,token,outcome=cur.fetchone()
        assert outcome=="READY"
        cur.execute("SELECT * FROM arbw.record_safe_candidate_failure"
                    "(%s,1,NULL,'IF-02','ERR-03')",(RUN,))
        row=cur.fetchone()
        assert row[0]==article
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)

def test_corrupted_wp_identity_still_releases_unique_owned_article(isolated):
    with isolated.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,45)",(RUN,))
        article,token,outcome=cur.fetchone()
        assert outcome=="READY"
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,46)",(RUN2,))
        foreign,foreign_token,outcome=cur.fetchone()
        assert outcome=="READY"
        cur.execute("SELECT * FROM arbw.record_safe_candidate_failure"
                    "(%s,1,46,'IF-02','ERR-03')",(RUN,))
        assert cur.fetchone()[0]==article
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(RUN2,uuid.UUID(foreign_token))



def test_normal_failed_finish_persists_st04_without_second_cleanup(isolated):
    """Direct TX-04 failed outcome itself must be atomic and durable."""
    with isolated.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,55)",(RUN,))
        article,token,outcome=cur.fetchone()
        assert outcome=="READY"
        cur.execute("SELECT * FROM arbw.finish_or_rebuild_if02_article("
                    "%s,%s,%s,'failed',NULL::jsonb)",
                    (RUN,int(article),uuid.UUID(token)))
        assert cur.fetchone()==(article,"ERROR",None)
        cur.execute("SELECT state_code,phase_code,failed_phase_code,"
                    "last_error_id,retry_count FROM arbw.article_state "
                    "WHERE article_id=%s",(article,))
        assert cur.fetchone()==("ST-04","PH-1","PH-1","ERR-03",1)
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT stage,error_id,result_code,safe_detail "
                    "FROM arbw.event_log WHERE article_id=%s",(article,))
        assert cur.fetchall()==[("IF-02","ERR-03","ERROR",{})]

def test_if02_compensating_cleanup_requires_original_owner_token(isolated):
    with isolated.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,66)", (RUN,))
        article, token, outcome = cur.fetchone()
        assert outcome == "READY"
        with pytest.raises(psycopg.Error):
            with isolated.cursor() as second:
                second.execute(
                    "SELECT * FROM arbw.record_safe_if02_cleanup(%s,1,66,%s)",
                    (RUN, uuid.uuid4()),
                )
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (RUN, uuid.UUID(token))
        cur.execute("SELECT count(*) FROM arbw.event_log")
        assert cur.fetchone() == (0,)
        cur.execute(
            "SELECT * FROM arbw.record_safe_if02_cleanup(%s,1,66,%s)",
            (RUN, uuid.UUID(token)),
        )
        assert cur.fetchone()[1] == "ERROR"
        cur.execute("SELECT state_code,last_error_id FROM arbw.article_state WHERE article_id=%s",
                    (article,))
        assert cur.fetchone() == ("ST-04","ERR-03")
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone() == (0,)


def test_if02_cleanup_does_not_claim_another_execution_token(isolated):
    with isolated.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,77)", (RUN2,))
        article, token, outcome = cur.fetchone()
        assert outcome == "READY"
        with pytest.raises(psycopg.Error):
            with isolated.cursor() as second:
                second.execute(
                    "SELECT * FROM arbw.record_safe_if02_cleanup(%s,1,77,%s)",
                    (RUN, uuid.UUID(token)),
                )
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (RUN2, uuid.UUID(token))


def test_unsafe_error_code_is_rejected_atomically(isolated):
    with pytest.raises(psycopg.Error):
        with isolated.cursor() as cur:
            cur.execute("SELECT * FROM arbw.record_safe_candidate_failure"
                        "(%s,1,42,'IF-02','ERR-99')",(RUN,))
    with isolated.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.event_log")
        assert cur.fetchone()==(0,)
