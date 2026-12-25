"""LOCK-08 / ERR-10: administrator recovery procedure uses the active DB function.

Only disposable CI PostgreSQL. The run must still be RUNNING when the safe
failure function is called, then closed with FAILURE; no raw DELETE or
manual event INSERT is part of the operator sequence.
"""
from __future__ import annotations
import json
import os
import uuid

import pytest

from manufacturing.tests.test_verified_resume_tx05_postgres import (
    RUN_A,RUN_B,apply_tx05,claim,create_run,final_run,snap,stage_first,
)

pytestmark=pytest.mark.skipif(
    not os.environ.get("ARBW_TEST_POSTGRES_DSN"),
    reason="disposable PostgreSQL+pgvector required",
)


@pytest.mark.parametrize("phase,stage,error_id,missing_lock",[
    ("PH-2","TX-05","ERR-05",False),
    ("PH-3","TX-06","ERR-06",True),
])
def test_interrupted_run_recovery_is_retriable_after_safe_failure(
    db,phase,stage,error_id,missing_lock
):
    with db.cursor() as c:
        c.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                  "arbw.article,arbw.sync_run RESTART IDENTITY CASCADE")
    article,first_gen=stage_first(db)
    _,token,g,_,status=claim(db)[0]
    assert status=="READY"
    if phase=="PH-3":
        assert apply_tx05(db,article,token,int(g)) == [(str(g),"PH-3",2)]
        # Model the interrupted run after PH-2 lock release / missing lease.
        # This is CI setup, not part of the runbook recovery SQL.
        with db.cursor() as c:
            c.execute("DELETE FROM arbw.article_lock WHERE article_id=%s "
                      "AND owner_execution_id=%s AND owner_token=%s "
                      "RETURNING article_id",
                      (article,RUN_A,uuid.UUID(token)))
            assert c.fetchone()==(article,)
    with db.cursor() as c:
        c.execute("SELECT state_code,phase_code,last_execution_id "
                  "FROM arbw.article_state WHERE article_id=%s",(article,))
        assert c.fetchone()==("ST-02",phase,RUN_A)
        c.execute("SELECT result_code FROM arbw.sync_run "
                  "WHERE execution_id=%s",(RUN_A,))
        assert c.fetchone()==("RUNNING",)
        # Section 3 of the approved recovery runbook, while RUNNING.
        c.execute("SELECT * FROM arbw.record_safe_candidate_failure("
                  "%s,1,42,%s,%s)",(RUN_A,stage,error_id))
        result=c.fetchone()
        assert result[0]==str(article) and result[1]=="ERROR"
        c.execute("SELECT state_code,phase_code,failed_phase_code,last_execution_id "
                  "FROM arbw.article_state WHERE article_id=%s",(article,))
        assert c.fetchone()==("ST-04",phase,phase,RUN_A)
        c.execute("SELECT count(*) FROM arbw.article_lock WHERE article_id=%s",
                  (article,))
        assert c.fetchone()==(0,)
        c.execute("SELECT count(*) FROM arbw.event_log "
                  "WHERE execution_id=%s AND article_id=%s "
                  "AND event_code='candidate_failed'",(RUN_A,article))
        assert c.fetchone()==(1,)
        # Section 4, only after every affected article was made ST-04.
        c.execute("SELECT * FROM arbw.finish_sync_run_guarded("
                  "%s,'FAILURE',1,0,0,1,0)",(RUN_A,))
        assert c.fetchone()[1]=="FAILURE"
    create_run(db,RUN_B)
    doc=snap(RUN_B)
    with db.cursor() as c:
        c.execute("SELECT * FROM arbw.reconcile_if02_generation(%s,1,42,%s)",
                  (RUN_B,json.dumps(doc)))
        row=c.fetchone()
        assert row[4]=="READY"
        assert row[3]=="PH-2"
        assert int(row[0])==article
        assert int(row[2]) != first_gen
        c.execute("SELECT state_code,phase_code,last_execution_id "
                  "FROM arbw.article_state WHERE article_id=%s",(article,))
        assert c.fetchone()==("ST-02","PH-2",RUN_B)
