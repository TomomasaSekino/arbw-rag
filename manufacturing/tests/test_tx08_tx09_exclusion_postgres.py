"""TX-08/09 verified public listing absence, bound to run and account."""
from __future__ import annotations
import json
import os
import re
import uuid
import psycopg
import pytest

from manufacturing.migrations.render_tx08_tx09_exclusion import render
from manufacturing.tests.test_verified_resume_tx05_postgres import RUN_A,create_run

pytestmark=pytest.mark.skipif(not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
                              reason="isolated PostgreSQL+pgvector only")

@pytest.fixture
def existing(db):
    with db.cursor() as cur:
        cur.execute(
            "TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
            "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE"
        )
    create_run(db)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.article(account_id,wp_post_id,baseline_exists,"
            "baseline_post_type,baseline_status) "
            "VALUES (1,42,true,'post','publish') RETURNING article_id"
        )
        article=cur.fetchone()[0]
        cur.execute(
            "INSERT INTO arbw.article_state(article_id,state_code,"
            "publication_code) VALUES (%s,'ST-03','PUB-02')",(article,)
        )
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN_A,))
        a,token,status=cur.fetchone()
        assert a==str(article) and status=="READY"
    return db,article,token

def snapshot():
    return {
        "request_id":str(RUN_A),"account_id":"1",
        "wp_post_id":"42","evidence":"absent_from_complete_public_list",
    }

def tx08(state,doc=None,token=None):
    db,article,lease=state
    with db.cursor() as cur:
        cur.execute("SELECT * FROM arbw.tx08_suppress_out_of_scope(%s,%s,%s,%s)",
                    (RUN_A,article,uuid.UUID(token or lease),
                     json.dumps(snapshot() if doc is None else doc)))
        return cur.fetchall()

def tx09(state,doc=None,token=None):
    db,article,lease=state
    with db.cursor() as cur:
        cur.execute("SELECT * FROM arbw.tx09_finalize_out_of_scope(%s,%s,%s,%s)",
                    (RUN_A,article,uuid.UUID(token or lease),
                     json.dumps(snapshot() if doc is None else doc)))
        return cur.fetchall()

def test_staged_positive_out_of_scope_becomes_final_suppression(existing):
    db,article,lease=existing
    assert tx08(existing)==[(str(article),"SUPPRESSED")]
    with db.cursor() as cur:
        cur.execute("SELECT state_code,publication_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-03","PUB-02")
        cur.execute("SELECT reason_code,execution_id FROM arbw.search_suppression")
        assert cur.fetchone()==("complete_deleted",RUN_A)
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(lease),)
    assert tx09(existing)==[(str(article),"EXCLUDED")]
    with db.cursor() as cur:
        cur.execute("SELECT state_code,phase_code,publication_code "
                    "FROM arbw.article_state")
        assert cur.fetchone()==("ST-06",None,"PUB-03")
        cur.execute("SELECT baseline_status FROM arbw.article")
        assert cur.fetchone()==(None,)
        cur.execute("SELECT baseline_exists FROM arbw.article")
        assert cur.fetchone()==(False,)
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT count(*) FROM arbw.event_log "
                    "WHERE event_code='exclusion_finalized'")
        assert cur.fetchone()==(1,)


@pytest.mark.parametrize("invalid",[
    {"request_id":"22222222-2222-4222-8222-222222222222"},
    {"account_id":"2"},
    {"wp_post_id":"43"},
    {"evidence":"unverified"},
    {"total":0},
    {"post_ids":[]},
])
def test_non_exclusion_or_wrong_identity_never_suppresses(existing,invalid):
    db,article,lease=existing
    evidence=snapshot()
    evidence.update(invalid)
    with pytest.raises(psycopg.Error):
        tx08(existing,doc=evidence)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.search_suppression")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT state_code,publication_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-03","PUB-02")
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(lease),)


def test_tx09_rejects_changed_evidence_and_wrong_lease(existing):
    db,article,lease=existing
    assert tx08(existing)==[(str(article),"SUPPRESSED")]
    changed=snapshot()
    changed["evidence"]="unverified"
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX09_COMPLETE_LIST_REQUIRED"):
        tx09(existing,doc=changed)
    with pytest.raises(psycopg.Error):
        tx09(existing,token=str(uuid.uuid4()))
    with db.cursor() as cur:
        cur.execute("SELECT state_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-03",)
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(lease),)
    assert tx09(existing)==[(str(article),"EXCLUDED")]


def test_tx09_before_tx08_never_acts_as_suppressed(existing):
    db,article,lease=existing
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX09_SUPPRESSION_MISSING"):
        tx09(existing)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.search_suppression")
        assert cur.fetchone()==(0,)


def test_exclusion_migration_and_rights(db):
    rendered=render()
    digest=re.search(r"VALUES \('0008_tx08_tx09_exclusion','([0-9a-f]{64})'\)",
                     rendered)
    assert digest
    with db.cursor() as cur:
        cur.execute("SELECT source_sha256 FROM arbw.schema_migration "
                    "WHERE migration_id='0008_tx08_tx09_exclusion'")
        assert cur.fetchone()==(digest.group(1),)
        cur.execute("SELECT count(*) FROM arbw.schema_migration")
        assert cur.fetchone()[0] >= 9
        for name in ("tx08_suppress_out_of_scope","tx09_finalize_out_of_scope"):
            sig=f"arbw.{name}(uuid,bigint,uuid,jsonb)"
            for role,allowed in (("db_sync",True),("db_search",False)):
                cur.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')",
                            (role,sig))
                assert cur.fetchone()==(allowed,)
        cur.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException,
                               match="ARBW_TX08_MIGRATION_ALREADY_APPLIED"):
                cur.execute(render(),prepare=False)
            cur.execute("ROLLBACK")
        finally:
            cur.execute("RESET ROLE")


def test_tx09_requires_matching_latest_tx08_evidence_digest(existing):
    """Retain the latest-TX08 digest check for the four-key assertion."""
    db,article,lease=existing
    assert tx08(existing)==[(str(article),"SUPPRESSED")]
    with db.cursor() as cur:
        cur.execute(
            "UPDATE arbw.event_log SET safe_detail=%s "
            "WHERE event_code='exclusion_suppressed' AND article_id=%s",
            (json.dumps({"snapshot_sha256":"0"*64}),article),
        )
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX09_EVIDENCE_MISMATCH"):
        tx09(existing)
    with db.cursor() as cur:
        cur.execute("SELECT state_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-03",)
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(lease),)
    assert tx08(existing)==[(str(article),"SUPPRESSED")]
    assert tx09(existing)==[(str(article),"EXCLUDED")]
    with db.cursor() as cur:
        cur.execute("SELECT baseline_exists,baseline_modified_at FROM arbw.article")
        assert cur.fetchone()==(False,None)

@pytest.mark.parametrize("invalid",[
    {"request_id":"22222222-2222-4222-8222-222222222222"},
    {"account_id":"2"},
    {"wp_post_id":"43"},
    {"evidence":"unverified"},
    {"post_ids":[]},
])
def test_tx09_rejects_wrong_four_key_assertion(existing,invalid):
    db,article,lease=existing
    assert tx08(existing)==[(str(article),"SUPPRESSED")]
    evidence=snapshot()
    evidence.update(invalid)
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX09_COMPLETE_LIST_REQUIRED"):
        tx09(existing,doc=evidence)
    with db.cursor() as cur:
        cur.execute("SELECT state_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-03",)
