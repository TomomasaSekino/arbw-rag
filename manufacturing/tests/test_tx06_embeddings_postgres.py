"""TX-06 source-bound migration and atomic pgvector embedding contract.

Synthetic 3-dimensional vectors from disposable PostgreSQL only.
"""
from __future__ import annotations

import json
import os
import re
import uuid

import psycopg
import pytest

from manufacturing.migrations.render_tx06_embeddings import render
from manufacturing.tests.test_verified_resume_tx05_postgres import (
    RUN_A, apply_tx05, claim, fail, stage_first,
)

pytestmark=pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="requires isolated PG16+pgvector",
)

VECTOR_FIELD="embed"+"ding"
PROVIDER="synthetic-provider"
MODEL="synthetic-model"
REVISION="synthetic-revision"
VECTORS=[
    {"chunk_index":0,VECTOR_FIELD:[0.2,0.3,0.4]},
    {"chunk_index":1,VECTOR_FIELD:[0.5,0.1,0.2]},
]

@pytest.fixture
def owned(db):
    with db.cursor() as cur:
        cur.execute(
            "TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
            " arbw.article,arbw.sync_run RESTART IDENTITY CASCADE"
        )
        cur.execute(
            "TRUNCATE arbw.chunk_embedding,arbw.embedding_condition "
            "RESTART IDENTITY CASCADE"
        )
    article,generation=stage_first(db)
    _,lease,_,_,_=claim(db)[0]
    assert apply_tx05(db,article,lease,generation)==[
        (str(generation),"PH-3",2)
    ]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.embedding_condition("
            "provider_code,model_id,model_revision,dimensions,lifecycle_state)"
            " VALUES (%s,%s,%s,3,'ACTIVE') RETURNING condition_id",
            (PROVIDER,MODEL,REVISION),
        )
        condition=cur.fetchone()[0]
    return db,article,generation,lease,condition


def commit(owned,vectors=None,*,run=RUN_A,token=None,condition=None,
           provider=PROVIDER,model=MODEL,revision=REVISION):
    db,article,generation,lease,condition_id=owned
    with db.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.commit_tx06_embeddings("
            "%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (run,article,uuid.UUID(token or lease),generation,
             condition or condition_id,provider,model,revision,
             json.dumps(VECTORS if vectors is None else vectors)),
        )
        return cur.fetchall()


def test_tx06_commit_under_actual_db_sync_role(owned):
    """Production invoker ACL: must pass with only the db_sync grants."""
    db, article, generation, lease, condition = owned
    with db.cursor() as cur:
        cur.execute("SELECT has_table_privilege('db_sync',"
                    " 'arbw.embedding_condition','SELECT')")
        assert cur.fetchone()[0] is True
        cur.execute("SELECT has_table_privilege('db_sync',"
                    " 'arbw.embedding_condition','UPDATE')")
        assert cur.fetchone()[0] is False
        cur.execute("SET ROLE db_sync")
        try:
            cur.execute("SELECT * FROM arbw.commit_tx06_embeddings("
                        "%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (RUN_A,article,uuid.UUID(lease),generation,condition,
                         PROVIDER,MODEL,REVISION,json.dumps(VECTORS)))
            assert cur.fetchall()==[(str(generation),"PH-4",2)]
        finally:
            cur.execute("RESET ROLE")


def test_tx06_commits_all_vectors_into_nonpublic_ph4_atomically(owned):
    db,article,generation,lease,condition=owned
    with db.cursor() as cur:
        cur.execute("UPDATE arbw.article_lock "
                    "SET heartbeat_at=clock_timestamp()-interval '1 hour'")
        cur.execute("SELECT heartbeat_at FROM arbw.article_lock")
        old=cur.fetchone()[0]
    assert commit(owned)==[(str(generation),"PH-4",2)]
    with db.cursor() as cur:
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-02","PH-4")
        cur.execute(
            "SELECT c.chunk_index,e.condition_id,public.vector_dims(e.embedding)"
            " FROM arbw.chunk_embedding e JOIN arbw.chunk c USING(chunk_id)"
            " ORDER BY c.chunk_index"
        )
        assert cur.fetchall()==[(0,condition,3),(1,condition,3)]
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone()==(1,)
        cur.execute("SELECT heartbeat_at FROM arbw.article_lock")
        assert cur.fetchone()[0]>old
        cur.execute("SELECT current_generation_id FROM arbw.article")
        assert cur.fetchone()==(None,)
        cur.execute("SELECT published_at FROM arbw.generation")
        assert cur.fetchone()==(None,)
        cur.execute("SELECT count(*) FROM arbw.search_suppression")
        assert cur.fetchone()==(0,)
    assert fail(db,article,lease,error="ERR-05")==[
        (str(article),"PH-4","FAILED")
    ]
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)


@pytest.mark.parametrize("vectors", [
    [{"chunk_index":0,VECTOR_FIELD:[0.2,0.3,0.4]}],
    [VECTORS[1],VECTORS[0]],
    [{"chunk_index":0,VECTOR_FIELD:[0.2,0.3]},
     {"chunk_index":1,VECTOR_FIELD:[0.5,0.1,0.2]}],
    [{"chunk_index":0,VECTOR_FIELD:[0,0,0]},
     {"chunk_index":1,VECTOR_FIELD:[0.5,0.1,0.2]}],
    [{"chunk_index":0,VECTOR_FIELD:[0.2,"secret",0.4]},
     {"chunk_index":1,VECTOR_FIELD:[0.5,0.1,0.2]}],
    [{"chunk_index":0,VECTOR_FIELD:[0.2,0.3,0.4],"extra":1},
     VECTORS[1]],
    [{"chunk_index":0,VECTOR_FIELD:[0.2,0.3,0.4]},
     {"chunk_index":2,VECTOR_FIELD:[0.5,0.1,0.2]}],
])
def test_invalid_or_partial_vector_set_rolls_back_ph3_and_lock(owned,vectors):
    db,article,generation,lease,_=owned
    with pytest.raises((psycopg.errors.RaiseException,psycopg.Error)):
        commit(owned,vectors)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.chunk_embedding")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-02","PH-3")
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(lease),)
    fail(db,article,lease)


@pytest.mark.parametrize("change",[
    {"provider":"wrong-provider"},
    {"model":"wrong-model"},
    {"revision":"wrong-revision"},
    {"token":"11111111-2222-4333-8444-555555555555"},
    {"run":uuid.UUID("99999999-9999-4999-8999-999999999999")},
])
def test_wrong_owner_or_embedding_identity_never_changes_chunks(owned,change):
    db,article,generation,lease,_=owned
    with pytest.raises((psycopg.errors.RaiseException,psycopg.Error)):
        commit(owned,**change)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.chunk_embedding")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT phase_code FROM arbw.article_state")
        assert cur.fetchone()==("PH-3",)
    fail(db,article,lease)


def test_inactive_model_and_double_commit_are_rejected(owned):
    db,article,generation,lease,condition=owned
    with db.cursor() as cur:
        cur.execute(
            "UPDATE arbw.embedding_condition SET lifecycle_state='RETIRED'"
            " WHERE condition_id=%s",(condition,)
        )
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX06_CONDITION_MISMATCH"):
        commit(owned)
    with db.cursor() as cur:
        cur.execute("UPDATE arbw.embedding_condition SET lifecycle_state='ACTIVE'"
                    " WHERE condition_id=%s",(condition,))
    assert commit(owned)==[(str(generation),"PH-4",2)]
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX06_PHASE_INVALID"):
        commit(owned)
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.chunk_embedding")
        assert cur.fetchone()==(2,)
    fail(db,article,lease)


def test_source_bound_migration_acl_and_duplicate_rejection(db):
    rendered=render()
    digest=re.search(
        r"VALUES \('0006_tx06_embeddings','([0-9a-f]{64})'\)",rendered
    )
    assert digest
    with db.cursor() as cur:
        cur.execute("SELECT source_sha256 FROM arbw.schema_migration "
                    "WHERE migration_id='0006_tx06_embeddings'")
        assert cur.fetchone()==(digest.group(1),)
        cur.execute("SELECT count(*) FROM arbw.schema_migration")
        assert cur.fetchone()[0] >= 9
        f="arbw.commit_tx06_embeddings(uuid,bigint,uuid,bigint,bigint,text,text,text,jsonb)"
        cur.execute("SELECT prosecdef FROM pg_proc WHERE oid=%s::regprocedure",(f,))
        assert cur.fetchone()==(False,)
        for role,allowed in [
            ("db_sync",True),("db_search",False),
            ("db_monitor",False),("db_backup",False),
        ]:
            cur.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')",
                        (role,f))
            assert cur.fetchone()==(allowed,)
        cur.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException,
                               match="ARBW_TX06_MIGRATION_ALREADY_APPLIED"):
                cur.execute(render(),prepare=False)
            cur.execute("ROLLBACK")
        finally:
            cur.execute("RESET ROLE")
