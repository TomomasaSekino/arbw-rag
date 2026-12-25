"""PR #123 R3: actual SQL outcomes must each leave one safe event.

This suite uses only the disposable PostgreSQL CI fixture. It does not call
WordPress, Voyage or the production n8n instance.
"""
from __future__ import annotations
import os
import uuid
import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="isolated PostgreSQL/pgvector CI required",
)


@pytest.mark.parametrize("difference,post_id,outcome", [
    ("ingress_failed", None, "ERROR"),
    ("empty", None, "EMPTY"),
    ("in_progress", 42, "DEFERRED"),
])
def test_candidate_lifecycle_result_has_exactly_one_event(db, difference, post_id, outcome):
    with db.cursor() as c:
        c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                  "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE")
        run = uuid.uuid4()
        c.execute("INSERT INTO arbw.sync_run (execution_id,trigger_type,mode)"
                  " VALUES (%s,'manual','normal')", (run,))
        c.execute("SELECT * FROM arbw.process_sync_candidate_lifecycle(%s,1,%s,%s)",
                  (run,post_id,difference))
        rows = c.fetchall()
        assert rows == [(str(post_id) if post_id is not None else None,outcome)]
        c.execute("SELECT result_code FROM arbw.event_log WHERE execution_id=%s",
                  (run,))
        logs = [row[0] for row in c.fetchall()]
        assert logs == [outcome], (difference, logs)


def test_failure_and_skip_have_safe_event(db):
    with db.cursor() as c:
        c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                  "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE")
        run = uuid.uuid4()
        c.execute("INSERT INTO arbw.sync_run (execution_id,trigger_type,mode)"
                  " VALUES (%s,'manual','normal')", (run,))
        c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)", (run,))
        article, token, status = c.fetchone()
        assert status == "READY"
        c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)", (run,))
        assert c.fetchone()[2] == "SKIPPED"
        c.execute("SELECT result_code FROM arbw.event_log "
                  "WHERE execution_id=%s ORDER BY event_id", (run,))
        assert [r[0] for r in c.fetchall()] == ["SKIPPED"]
        c.execute("SELECT * FROM arbw.record_safe_candidate_failure("
                  "%s,1,42,'IF-02','ERR-03')", (run,))
        assert c.fetchone()[1] == "ERROR"
        c.execute("SELECT result_code FROM arbw.event_log "
                  "WHERE execution_id=%s ORDER BY event_id", (run,))
        assert [r[0] for r in c.fetchall()] == ["SKIPPED", "ERROR"]


def test_updated_outcome_has_exactly_one_published_event(db):
    from manufacturing.tests.test_migration_0012_postgres import (
        prepare_published_then_failed_ph3,
    )
    from manufacturing.tests.test_verified_resume_tx05_postgres import RUN_A
    article, old, _, _ = prepare_published_then_failed_ph3(db)
    with db.cursor() as c:
        c.execute("SELECT result_code FROM arbw.event_log "
                  "WHERE execution_id=%s AND article_id=%s "
                  "AND event_code='generation_published'",(RUN_A,article))
        assert [r[0] for r in c.fetchall()] == ["SUCCESS"]


def test_excluded_outcome_has_exactly_one_final_event(db):
    from manufacturing.tests.test_verified_resume_tx05_postgres import (
        RUN_A, create_run,
    )
    import json
    with db.cursor() as c:
        c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                  "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE")
    create_run(db,RUN_A)
    with db.cursor() as c:
        c.execute("INSERT INTO arbw.article(account_id,wp_post_id,baseline_exists,"
                  "baseline_post_type,baseline_status) "
                  "VALUES (1,42,true,'post','publish') RETURNING article_id")
        article=c.fetchone()[0]
        c.execute("INSERT INTO arbw.article_state(article_id,state_code,"
                  "publication_code) VALUES (%s,'ST-03','PUB-02')",(article,))
        c.execute("SELECT * FROM arbw.begin_if02_article(%s,1,42)",(RUN_A,))
        _,lease,status=c.fetchone()
        assert status=="READY"
    evidence={"request_id":str(RUN_A),"account_id":"1",
              "wp_post_id":"42","evidence":"absent_from_complete_public_list"}
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.tx08_suppress_out_of_scope(%s,%s,%s,%s)",
                  (RUN_A,article,uuid.UUID(lease),json.dumps(evidence)))
        assert c.fetchone()[1]=="SUPPRESSED"
        c.execute("SELECT * FROM arbw.tx09_finalize_out_of_scope(%s,%s,%s,%s)",
                  (RUN_A,article,uuid.UUID(lease),json.dumps(evidence)))
        assert c.fetchone()[1]=="EXCLUDED"
        c.execute("SELECT result_code FROM arbw.event_log "
                  "WHERE execution_id=%s AND article_id=%s "
                  "AND event_code='exclusion_finalized'",(RUN_A,article))
        assert [r[0] for r in c.fetchall()] == ["SUCCESS"]


def test_0013_migration_is_versioned_and_reapplication_is_rejected(db):
    import re
    import psycopg
    from manufacturing.migrations.render_sync_outcome_events import render

    sql = render()
    assert sql.count("CREATE OR REPLACE FUNCTION arbw.") == 1
    assert "0012_retry_public_list" in sql
    assert "__INSTALL_0013__" not in sql
    assert "__SOURCE_SHA256_0013__" not in sql
    digest=re.search(r"VALUES \('0013_sync_outcome_events','([0-9a-f]{64})'\)",sql)
    assert digest
    with db.cursor() as c:
        c.execute("SELECT source_sha256 FROM arbw.schema_migration "
                  "WHERE migration_id='0013_sync_outcome_events'")
        assert c.fetchone()==(digest.group(1),)
        signature="arbw.process_sync_candidate_lifecycle(uuid,bigint,bigint,text)"
        for role,allowed in (("db_sync",True),("db_search",False)):
            c.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')",
                      (role,signature))
            assert c.fetchone()==(allowed,)
        c.execute("SET ROLE db_migrator")
        try:
            with pytest.raises(psycopg.errors.RaiseException,
                               match="ARBW_0013_ALREADY_APPLIED"):
                c.execute(sql,prepare=False)
            c.execute("ROLLBACK")
        finally:
            c.execute("RESET ROLE")


def test_site_failure_finalization_is_terminal_not_left_running(db):
    run=uuid.uuid4()
    with db.cursor() as c:
        c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                  "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE")
        c.execute("INSERT INTO arbw.sync_run(execution_id,trigger_type,mode) "
                  "VALUES (%s,'manual','normal')",(run,))
        c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                  "%s,'FAILURE',0,0,0,1,0)",(run,))
        assert c.fetchone()==(str(run),"FAILURE")
        c.execute("SELECT result_code,ended_at IS NOT NULL FROM arbw.sync_run "
                  "WHERE execution_id=%s",(run,))
        assert c.fetchone()==("FAILURE",True)
        c.execute("SELECT count(*) FROM arbw.sync_run "
                  "WHERE execution_id=%s AND result_code='RUNNING'",(run,))
        assert c.fetchone()==(0,)
