"""D4: deadline deferrals are logged by db_sync without mutating article state.

Only the disposable CI PostgreSQL/pgvector service is used.
"""
from __future__ import annotations

import os
import uuid

import pytest

pytestmark=pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="isolated PostgreSQL/pgvector CI required",
)

# Kept equal to the new Postgres node: same SQL and bind arguments.
DEFER_SQL = (
    "INSERT INTO arbw.event_log "
    "(execution_id,article_id,component_code,function_id,event_code,"
    "result_code,stage,safe_detail) "
    "VALUES (%s::uuid,NULL,'CMP-06','STAT-03',"
    "'sync_deferred_deadline','DEFERRED','SYNC','{}'::jsonb) "
    "RETURNING event_id::text AS event_id, result_code"
)


def test_db_sync_deadline_event_exactly_once_without_article_mutation(db):
    run=uuid.uuid4()
    with db.cursor() as c:
        c.execute(
            "TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
            "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE"
        )
        c.execute("INSERT INTO arbw.sync_run(execution_id,trigger_type,mode) "
                  "VALUES (%s,'manual','normal')",(run,))
        c.execute("INSERT INTO arbw.article(account_id,wp_post_id) "
                  "VALUES (1,42) RETURNING article_id")
        article=c.fetchone()[0]
        c.execute("INSERT INTO arbw.article_state(article_id,state_code,phase_code) "
                  "VALUES (%s,'ST-02','PH-2')",(article,))
        c.execute("SELECT article_id,account_id,wp_post_id,current_generation_id "
                  "FROM arbw.article ORDER BY article_id")
        articles_before=c.fetchall()
        c.execute("SELECT article_id,state_code,phase_code,failed_phase_code,"
                  "last_execution_id FROM arbw.article_state ORDER BY article_id")
        states_before=c.fetchall()
        c.execute("SELECT article_id,owner_execution_id,owner_token "
                  "FROM arbw.article_lock ORDER BY article_id")
        locks_before=c.fetchall()
        c.execute("SELECT generation_id,article_id,published_at "
                  "FROM arbw.generation ORDER BY generation_id")
        generations_before=c.fetchall()
        # The production node uses $1; this synthetic test uses the
        # psycopg bind placeholder for the identical INSERT statement.
        c.execute("SET ROLE db_sync")
        try:
            c.execute(DEFER_SQL,(run,))
            event_id,result_code=c.fetchone()
            assert int(event_id)>0 and result_code=="DEFERRED"
        finally:
            c.execute("RESET ROLE")
        c.execute("SELECT execution_id,article_id,component_code,function_id,"
                  "event_code,result_code,stage,safe_detail "
                  "FROM arbw.event_log WHERE execution_id=%s",(run,))
        assert c.fetchall()==[(
            run,None,"CMP-06","STAT-03","sync_deferred_deadline",
            "DEFERRED","SYNC",{},
        )]
        c.execute("SELECT article_id,account_id,wp_post_id,current_generation_id "
                  "FROM arbw.article ORDER BY article_id")
        assert c.fetchall()==articles_before
        c.execute("SELECT article_id,state_code,phase_code,failed_phase_code,"
                  "last_execution_id FROM arbw.article_state ORDER BY article_id")
        assert c.fetchall()==states_before
        c.execute("SELECT article_id,owner_execution_id,owner_token "
                  "FROM arbw.article_lock ORDER BY article_id")
        assert c.fetchall()==locks_before
        c.execute("SELECT generation_id,article_id,published_at "
                  "FROM arbw.generation ORDER BY generation_id")
        assert c.fetchall()==generations_before
