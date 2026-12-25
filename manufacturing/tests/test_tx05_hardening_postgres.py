"""PostgreSQL 16/pgvector validation for immutable 0005 TX-05 hardening.

Synthetic articles only; no production DB, WordPress or live n8n invocation.
"""
from __future__ import annotations

import json
import os
import re
import uuid

import psycopg
import pytest

from manufacturing.migrations.render_tx05_hardening import render
from manufacturing.tests.test_verified_resume_tx05_postgres import (
    RUN_A, RUN_B, apply_tx05, claim, fail, stage_first,
    create_run, snap, final_run,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="requires isolated PostgreSQL+pgvector service",
)


@pytest.fixture
def clean(db):
    with db.cursor() as cur:
        cur.execute(
            "TRUNCATE arbw.article_lock, arbw.event_log, arbw.article_state,"
            " arbw.article, arbw.sync_run RESTART IDENTITY CASCADE"
        )
    return db


@pytest.mark.parametrize("items", [
    [
        {"chunk_index": 0, "start_offset": 0, "end_offset": 3, "chunk_text": "abc"},
        {"chunk_index": 1, "start_offset": 0, "end_offset": 5, "chunk_text": "abcde"},
    ],
    [
        {"chunk_index": 0, "start_offset": 0, "end_offset": 3, "chunk_text": "abc"},
        {"chunk_index": 1, "start_offset": 2, "end_offset": 4, "chunk_text": "cd"},
        {"chunk_index": 2, "start_offset": 1, "end_offset": 5, "chunk_text": "bcde"},
    ],
])
def test_backward_or_equal_start_is_rejected_atomically(clean, items):
    article, generation = stage_first(clean)
    _, token, _, _, _ = claim(clean)[0]
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_TX05_CHUNK_INVALID"):
        apply_tx05(clean, article, token, generation, items=items)
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.chunk")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone() == ("ST-02", "PH-2")
        cur.execute("SELECT owner_token FROM arbw.article_lock WHERE article_id=%s",
                    (article,))
        assert cur.fetchone() == (uuid.UUID(token),)
    fail(clean, article, token)


def test_tx05_heartbeat_refresh_is_owner_scoped_and_atomic(clean):
    article, generation = stage_first(clean)
    _, token, _, _, _ = claim(clean)[0]
    with clean.cursor() as cur:
        cur.execute(
            "UPDATE arbw.article_lock SET heartbeat_at=clock_timestamp()-interval '1 hour'"
            " WHERE article_id=%s AND owner_token=%s",
            (article, uuid.UUID(token)),
        )
        cur.execute("SELECT heartbeat_at FROM arbw.article_lock WHERE article_id=%s",
                    (article,))
        stale = cur.fetchone()[0]
    assert apply_tx05(clean, article, token, generation) == [
        (str(generation), "PH-3", 2)
    ]
    with clean.cursor() as cur:
        cur.execute(
            "SELECT owner_execution_id,owner_token,heartbeat_at FROM arbw.article_lock"
            " WHERE article_id=%s", (article,)
        )
        owner, current_token, refreshed = cur.fetchone()
        assert owner == RUN_A and current_token == uuid.UUID(token)
        assert refreshed > stale
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone() == ("ST-02", "PH-3")
    fail(clean, article, token, error="ERR-05")


@pytest.mark.parametrize("bad", ["ERR-00", "ERR-13", "ERR-99", "ERR-999", "ERR-AB", ""])
def test_non_design_error_ids_cannot_release_lock_or_change_state(clean, bad):
    article, _ = stage_first(clean)
    _, token, _, _, _ = claim(clean)[0]
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_WORK_SAFE_ERROR_ID_REQUIRED"):
        fail(clean, article, token, error=bad)
    with clean.cursor() as cur:
        cur.execute("SELECT state_code,phase_code,last_error_id FROM arbw.article_state")
        assert cur.fetchone() == ("ST-02", "PH-2", None)
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (uuid.UUID(token),)
    fail(clean, article, token, error="ERR-12")


def test_0005_migration_is_source_bound_and_privileged(clean):
    rendered = render()
    match = re.search(r"VALUES \('0005_tx05_hardening','([0-9a-f]{64})'\)", rendered)
    assert match
    with clean.cursor() as cur:
        cur.execute("SELECT source_sha256 FROM arbw.schema_migration "
                    "WHERE migration_id='0005_tx05_hardening'")
        assert cur.fetchone() == (match.group(1),)
        cur.execute("SELECT count(*) FROM arbw.schema_migration")
        assert cur.fetchone()[0] >= 9
        for fun in [
            "arbw.commit_tx05_chunks(uuid,bigint,uuid,bigint,text,jsonb)",
            "arbw.fail_owned_work_article(uuid,bigint,uuid,text)",
            "arbw.reconcile_if02_generation(uuid,bigint,bigint,jsonb)",
            "arbw.finish_or_rebuild_if02_article(uuid,bigint,uuid,text,jsonb)",
        ]:
            cur.execute("SELECT prosecdef FROM pg_proc WHERE oid=%s::regprocedure",
                        (fun,))
            assert cur.fetchone() == (False,)
            for role, expect in [("db_sync", True), ("db_search", False)]:
                cur.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')",
                            (role, fun))
                assert cur.fetchone() == (expect,)
        cur.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException,
                               match="ARBW_TX05_HARDEN_MIGRATION_ALREADY_APPLIED"):
                cur.execute(render(), prepare=False)
            cur.execute("ROLLBACK")
        finally:
            cur.execute("RESET ROLE")


def reconcile(db, run=RUN_A, wp=42, data=None):
    with db.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.reconcile_if02_generation(%s,1,%s,%s)",
            (run,wp,json.dumps(snap(run,str(wp)) if data is None else data)),
        )
        return cur.fetchall()


def test_reconcile_same_snapshot_reuses_exact_open_generation(clean):
    a, original = stage_first(clean)
    rows = reconcile(clean)
    assert rows[0][0] == str(a)
    assert rows[0][2] == str(original)
    assert rows[0][3:] == ("PH-2","READY")
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.generation")
        assert cur.fetchone() == (1,)
    assert fail(clean,a,rows[0][1]) == [(str(a),"PH-2","FAILED")]


@pytest.mark.parametrize("change", [
    lambda x: x["article"].update({"post_content":"<p>Changed synthetic body</p>"}),
    lambda x: x["article"].update({"post_title":"New synthetic title"}),
    lambda x: x["article"].update({"category_ids":["17"]}),
    lambda x: x["article"].update({"url":"https://example.org/changed"}),
])
def test_reconcile_changed_snapshot_replaces_only_unpublished_work(clean,change):
    a, original = stage_first(clean)
    changed = snap()
    change(changed)
    rows = reconcile(clean,data=changed)
    assert len(rows)==1
    _,token,new_generation,phase,status=rows[0]
    assert phase=="PH-2" and status=="READY"
    assert int(new_generation)!=original
    with clean.cursor() as cur:
        cur.execute(
            "SELECT generation_id FROM arbw.generation WHERE article_id=%s",
            (a,),
        )
        assert cur.fetchall()==[(int(new_generation),)]
        cur.execute(
            "SELECT raw_body FROM arbw.generation_work WHERE generation_id=%s",
            (int(new_generation),),
        )
        assert cur.fetchone()==(changed["article"]["post_content"],)
        cur.execute(
            "SELECT title,source_url,category_ids FROM arbw.generation_metadata"
            " WHERE generation_id=%s", (int(new_generation),),
        )
        title,url,terms=cur.fetchone()
        assert title==changed["article"]["post_title"]
        assert url==changed["article"]["url"]
        assert terms==changed["article"]["category_ids"]
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-02","PH-2")
        cur.execute("SELECT COUNT(*) FROM arbw.search_suppression")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT current_generation_id FROM arbw.article")
        assert cur.fetchone()==(None,)
    fail(clean,a,token)


def test_reconcile_changed_snapshot_after_prior_run_terminated(clean):
    a,original=stage_first(clean)
    _,token,_,_,_=claim(clean)[0]
    fail(clean,a,token)
    final_run(clean)
    create_run(clean,RUN_B)
    updated=snap(RUN_B)
    updated["article"]["post_content"]="<p>updated on WordPress</p>"
    result=reconcile(clean,run=RUN_B,data=updated)[0]
    assert result[2] != str(original)
    assert result[3:] == ("PH-2","READY")
    with clean.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM arbw.generation")
        assert cur.fetchone() == (1,)
        cur.execute("SELECT owner_execution_id FROM arbw.article_lock")
        assert cur.fetchone() == (RUN_B,)
    fail(clean,a,result[1],run=RUN_B)


def test_invalid_recheck_must_preserve_old_generation(clean):
    a,original=stage_first(clean)
    invalid=snap()
    invalid["article"].pop("post_content")
    with pytest.raises(psycopg.errors.RaiseException):
        reconcile(clean,data=invalid)
    with clean.cursor() as cur:
        cur.execute("SELECT generation_id FROM arbw.generation")
        assert cur.fetchall()==[(original,)]
        cur.execute("SELECT COUNT(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-02","PH-2")


def test_reconcile_owner_collision_never_replaces_open_generation(clean):
    a,original=stage_first(clean)
    with clean.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN_A,))
        _,lease,status=cur.fetchone()
    assert status=="READY"
    changed=snap()
    changed["article"]["post_content"]="new synthetic text"
    result=reconcile(clean,data=changed)[0]
    assert result[3:] == (None,"SKIPPED")
    with clean.cursor() as cur:
        cur.execute("SELECT generation_id FROM arbw.generation")
        assert cur.fetchall()==[(original,)]
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(lease),)
        cur.execute(
            "SELECT * FROM arbw.finish_if02_article(%s,%s,%s,'failed',NULL)",
            (RUN_A,a,uuid.UUID(lease)),
        )
        assert cur.fetchall()==[(str(a),"ERROR",None)]


def test_db_sync_can_reconcile_changed_work_but_db_search_cannot(clean):
    article, old_gen = stage_first(clean)
    updated = snap()
    updated["article"]["post_title"] = "Approved synthetic source changed"
    with clean.cursor() as cur:
        cur.execute("SET ROLE db_sync")
        try:
            cur.execute(
                "SELECT * FROM arbw.reconcile_if02_generation(%s,1,%s,%s)",
                (RUN_A,42,json.dumps(updated)),
            )
            entry = cur.fetchone()
            assert entry[2] != str(old_gen)
            assert entry[3:] == ("PH-2","READY")
            cur.execute(
                "SELECT * FROM arbw.fail_owned_work_article(%s,%s,%s,'ERR-05')",
                (RUN_A,article,uuid.UUID(entry[1])),
            )
            assert cur.fetchone()==(str(article),"PH-2","FAILED")
        finally:
            cur.execute("RESET ROLE")
        cur.execute("SET ROLE db_search")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute(
                    "SELECT * FROM arbw.reconcile_if02_generation(%s,1,%s,%s)",
                    (RUN_A,42,json.dumps(updated)),
                )
        finally:
            cur.execute("RESET ROLE")


def test_owned_if02_stage_exact_snapshot_does_not_reissue_generation(clean):
    article,original=stage_first(clean)
    with clean.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN_A,))
        a,token,state=cur.fetchone()
        assert a==str(article) and state=="READY"
        cur.execute(
            "SELECT * FROM arbw.finish_or_rebuild_if02_article(%s,%s,%s,"
            "'in_scope',%s)",
            (RUN_A,article,uuid.UUID(token),json.dumps(snap())),
        )
        assert cur.fetchall()==[(str(article),"DEFERRED",str(original))]
        cur.execute("SELECT count(*) FROM arbw.generation")
        assert cur.fetchone()==(1,)
        cur.execute("SELECT count(*) FROM arbw.article_lock")
        assert cur.fetchone()==(0,)


def _prepare_inherited_st02_with_current_owner(clean):
    """Arrange the prior run's ST-02, then claim it under RUN_B."""
    article, original = stage_first(clean)
    with clean.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.finish_sync_run_guarded("
            "%s,'PARTIAL_FAILURE',1,0,0,0,0)", (RUN_A,),
        )
        assert len(cur.fetchall()) == 1
    create_run(clean, RUN_B)
    changed = snap(RUN_B)
    changed["article"]["post_title"] = "Changed in second execution"
    with clean.cursor() as cur:
        cur.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)", (RUN_B,))
        a, token, status = cur.fetchone()
        assert a == str(article) and status == "READY"
    return article, original, uuid.UUID(token), changed


def test_owned_if02_st02_from_different_execution_is_not_stolen(clean):
    # These guards must PASS normally, independently of the known TX11 defect.
    article, original, token, changed = _prepare_inherited_st02_with_current_owner(clean)
    with clean.cursor() as cur:
        with pytest.raises(psycopg.errors.RaiseException,
                           match="ARBW_RESTAGE_RECOVERY_NOT_APPROVED"):
            cur.execute(
                "SELECT * FROM arbw.finish_or_rebuild_if02_article("
                "%s,%s,%s,'in_scope',%s)",
                (RUN_B, article, token, json.dumps(changed)),
            )
        cur.execute("SELECT generation_id FROM arbw.generation")
        assert cur.fetchall() == [(original,)]
        cur.execute("SELECT owner_execution_id,owner_token FROM arbw.article_lock")
        assert cur.fetchone() == (RUN_B, token)


def test_current_owner_can_fail_inherited_st02_after_tx11_successor(clean):
    article, original, token, _ = _prepare_inherited_st02_with_current_owner(clean)
    with clean.cursor() as cur:
        cur.execute(
            "SELECT * FROM arbw.finish_if02_article(%s,%s,%s,'failed',NULL)",
            (RUN_B, article, token),
        )
        assert cur.fetchall() == [(str(article), "ERROR", None)]
        cur.execute("SELECT owner_token FROM arbw.article_lock WHERE article_id=%s",
                    (article,))
        assert cur.fetchone() is None
        cur.execute("SELECT state_code,last_execution_id,failed_phase_code "
                    "FROM arbw.article_state WHERE article_id=%s", (article,))
        assert cur.fetchone() == ("ST-04", RUN_B, "PH-2")




def seed_owned_ph2_chunk(db,generation):
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.chunk(generation_id,chunk_index,start_offset,"
            "end_offset,chunk_text,chunk_sha256) VALUES "
            "(%s,0,0,3,'old',encode(sha256(convert_to('old','UTF8')),'hex'))",
            (generation,),
        )


def test_sql06_owned_ph2_chunk_rebuild_is_atomic_and_complete(clean):
    article,generation=stage_first(clean)
    owner=claim(clean)[0][1]
    seed_owned_ph2_chunk(clean,generation)
    with clean.cursor() as cur:
        cur.execute("SELECT chunk_text FROM arbw.chunk WHERE generation_id=%s",
                    (generation,))
        assert cur.fetchone()==("old",)
    assert apply_tx05(clean,article,owner,generation)==[
        (str(generation),"PH-3",2)
    ]
    with clean.cursor() as cur:
        cur.execute(
            "SELECT chunk_index,chunk_text FROM arbw.chunk "
            "WHERE generation_id=%s ORDER BY chunk_index", (generation,),
        )
        assert cur.fetchall()==[(0,"abc"),(1,"cde")]
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-02","PH-3")
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(owner),)
    fail(clean,article,owner)


def test_sql06_malformed_rebuild_restores_old_chunks_and_owner(clean):
    article,generation=stage_first(clean)
    owner=claim(clean)[0][1]
    seed_owned_ph2_chunk(clean,generation)
    invalid=[
        {"chunk_index":0,"start_offset":0,"end_offset":3,"chunk_text":"abc"},
        {"chunk_index":1,"start_offset":0,"end_offset":5,"chunk_text":"abcde"},
    ]
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX05_CHUNK_INVALID"):
        apply_tx05(clean,article,owner,generation,items=invalid)
    with clean.cursor() as cur:
        cur.execute(
            "SELECT chunk_index,chunk_text FROM arbw.chunk "
            "WHERE generation_id=%s ORDER BY chunk_index",(generation,),
        )
        assert cur.fetchall()==[(0,"old")]
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-02","PH-2")
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(owner),)
    fail(clean,article,owner)


def test_sql06_never_cascade_deletes_existing_embedding(clean):
    article,generation=stage_first(clean)
    owner=claim(clean)[0][1]
    seed_owned_ph2_chunk(clean,generation)
    with clean.cursor() as cur:
        cur.execute(
            "INSERT INTO arbw.embedding_condition("
            "provider_code,model_id,model_revision,dimensions) "
            "VALUES ('synthetic-retry','synthetic-retry','v1',3) "
            "RETURNING condition_id"
        )
        condition=cur.fetchone()[0]
        cur.execute(
            "INSERT INTO arbw.chunk_embedding(chunk_id,condition_id,embedding)"
            " SELECT chunk_id,%s,'[0.1,0.2,0.3]'::public.vector "
            "FROM arbw.chunk WHERE generation_id=%s",
            (condition,generation),
        )
    with pytest.raises(psycopg.errors.RaiseException,
                       match="ARBW_TX05_REBUILD_EMBEDDING_EXISTS"):
        apply_tx05(clean,article,owner,generation)
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM arbw.chunk_embedding")
        assert cur.fetchone()==(1,)
        cur.execute("SELECT chunk_text FROM arbw.chunk WHERE generation_id=%s",
                    (generation,))
        assert cur.fetchone()==("old",)
        cur.execute("SELECT state_code,phase_code FROM arbw.article_state")
        assert cur.fetchone()==("ST-02","PH-2")
        cur.execute("SELECT owner_token FROM arbw.article_lock")
        assert cur.fetchone()==(uuid.UUID(owner),)
    fail(clean,article,owner)
