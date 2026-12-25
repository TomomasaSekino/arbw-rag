CREATE OR REPLACE FUNCTION arbw.reconcile_if02_generation(
    p_execution uuid,p_account_id bigint,p_wp_post_id bigint,p_snapshot jsonb
) RETURNS TABLE(article_id text,owner_token text,generation_id text,
                phase_code text,outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_reconcile$
DECLARE
    v_error text;
    v_article bigint;
    v_state text;
    v_phase text;
    v_failed text;
    v_last_run uuid;
    v_old_generation bigint;
    v_token uuid;
    v_finished text;
BEGIN
    -- A failed ST-04/ST-05 candidate is always fetched and rebuilt from scratch,
    -- including PH-2 when the source happens to be unchanged. Only active
    -- ST-02/PH-2 work may reuse its existing unpublished generation.
    IF NOT EXISTS (
        SELECT 1 FROM arbw.article a JOIN arbw.article_state s USING(article_id)
        WHERE a.account_id=p_account_id AND a.wp_post_id=p_wp_post_id
          AND s.state_code IN ('ST-04','ST-05')
    ) THEN
        BEGIN
            RETURN QUERY SELECT * FROM arbw.resume_if02_generation(
                p_execution,p_account_id,p_wp_post_id,p_snapshot
            );
            RETURN;
        EXCEPTION WHEN raise_exception THEN
            GET STACKED DIAGNOSTICS v_error=MESSAGE_TEXT;
            IF v_error <> 'ARBW_RESUME_SNAPSHOT_CHANGED' THEN
                RAISE;
            END IF;
        END;
    END IF;

    -- Eligibility and prior-run terminality are checked under row locks.
    -- Repeat eligibility checks under row locks before deleting any work.
    PERFORM 1 FROM arbw.sync_run r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RECONCILE_INACTIVE_RUN'; END IF;

    SELECT a.article_id,s.state_code,s.phase_code,s.failed_phase_code,
           s.last_execution_id
    INTO v_article,v_state,v_phase,v_failed,v_last_run
    FROM arbw.article a JOIN arbw.article_state s USING(article_id)
    WHERE a.account_id=p_account_id AND a.wp_post_id=p_wp_post_id FOR UPDATE OF a,s;
    IF NOT FOUND OR NOT (
          (v_state='ST-02' AND v_phase='PH-2' AND v_last_run=p_execution)
          OR
          (v_state IN ('ST-04','ST-05')
           AND v_phase IN ('PH-1','PH-2','PH-3','PH-4')
           AND v_failed=v_phase AND v_last_run IS NOT NULL
           AND (v_last_run=p_execution OR EXISTS(
                SELECT 1 FROM arbw.sync_run previous
                WHERE previous.execution_id=v_last_run
                  AND previous.ended_at IS NOT NULL
                  AND previous.result_code<>'RUNNING'
              )))
       )
    THEN RAISE EXCEPTION 'ARBW_RECONCILE_STATE_NOT_ELIGIBLE'; END IF;

    INSERT INTO arbw.article_lock AS new_lock(
        article_id,owner_execution_id,owner_token
    ) VALUES(v_article,p_execution,gen_random_uuid())
    ON CONFLICT ON CONSTRAINT article_lock_pkey DO NOTHING
    RETURNING new_lock.owner_token INTO v_token;
    IF v_token IS NULL THEN
        INSERT INTO arbw.event_log(
            execution_id,article_id,component_code,function_id,event_code,
            result_code,stage,safe_detail
        ) VALUES(
            p_execution,v_article,'CMP-06','STAT-03','lock_skipped',
            'SKIPPED','TX-03','{}'::jsonb
        );
        article_id:=v_article::text;
        owner_token:=NULL;
        generation_id:=NULL;
        phase_code:=NULL;
        outcome_code:='SKIPPED';
        RETURN NEXT;
        RETURN;
    END IF;

    SELECT g.generation_id INTO v_old_generation FROM arbw.generation g
    WHERE g.article_id=v_article AND g.published_at IS NULL
    FOR UPDATE;
    -- Only the unpublished work of this article can be deleted. The
    -- existing ON DELETE CASCADE FKs also clear chunks and vectors.
    IF v_old_generation IS NULL THEN
        IF v_phase <> 'PH-1' THEN
            RAISE EXCEPTION 'ARBW_RECONCILE_OPEN_GENERATION_MISSING';
        END IF;
    ELSE
        IF EXISTS(
            SELECT 1 FROM arbw.article a
            WHERE a.article_id=v_article
              AND a.current_generation_id=v_old_generation
        ) THEN RAISE EXCEPTION 'ARBW_RECONCILE_PUBLISHED_GENERATION'; END IF;
        DELETE FROM arbw.generation g
        WHERE g.generation_id=v_old_generation AND g.article_id=v_article
          AND g.published_at IS NULL;
        IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RECONCILE_OLD_DELETE_FAILED'; END IF;
    END IF;

        -- TX-04's strict IF-02 validator runs against the newly observed
    -- snapshot, and its ordinary release is part of this transaction.
    SELECT f.outcome_code INTO v_finished
    FROM arbw.finish_if02_article(
        p_execution,v_article,v_token,'in_scope',p_snapshot
    ) f;
    IF v_finished IS DISTINCT FROM 'DEFERRED' THEN
        RAISE EXCEPTION 'ARBW_RECONCILE_RESTAGE_FAILED';
    END IF;

    -- Reclaim the new PH-2 work within the SAME transaction, returning a
    -- live owner token for the immediately following TX-05 work.
    RETURN QUERY SELECT * FROM arbw.resume_if02_generation(
        p_execution,p_account_id,p_wp_post_id,p_snapshot
    );
END;
$arbw_reconcile$;


-- D2: the workflow has already verified the complete public listing.
-- TX08/TX09 only verify the same-run/account/article absence assertion.
-- Keep the existing TX08-to-TX09 evidence digest comparison.
CREATE OR REPLACE FUNCTION arbw.tx08_suppress_out_of_scope(
    p_execution uuid,p_article_id bigint,p_token uuid,p_snapshot jsonb
) RETURNS TABLE(article_id text,outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER AS $arbw_tx08$
DECLARE
 v_wp bigint;v_account bigint;v_digest text;
BEGIN
 PERFORM 1 FROM arbw.sync_run r WHERE r.execution_id=p_execution
   AND r.result_code='RUNNING' AND r.ended_at IS NULL FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX08_RUN_NOT_ACTIVE'; END IF;
 SELECT a.wp_post_id,a.account_id INTO v_wp,v_account FROM arbw.article a
 JOIN arbw.article_lock l USING(article_id)
 WHERE a.article_id=p_article_id AND l.owner_execution_id=p_execution
   AND l.owner_token=p_token FOR UPDATE OF a,l;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX08_NOT_OWNER'; END IF;
 PERFORM 1 FROM arbw.article_state s WHERE s.article_id=p_article_id
   AND s.state_code IN ('ST-01','ST-03','ST-04','ST-05','ST-06') FOR UPDATE OF s;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX08_STATE_NOT_ELIGIBLE'; END IF;

 IF jsonb_typeof(p_snapshot) IS DISTINCT FROM 'object'
    OR (SELECT count(*) FROM jsonb_object_keys(
      CASE WHEN jsonb_typeof(p_snapshot)='object' THEN p_snapshot ELSE '{}'::jsonb END
    ))<>4
    OR NOT COALESCE(p_snapshot ?& ARRAY['request_id','account_id','wp_post_id','evidence'],false)
    OR p_snapshot->>'request_id' IS DISTINCT FROM p_execution::text
    OR p_snapshot->>'account_id' IS DISTINCT FROM v_account::text
    OR p_snapshot->>'wp_post_id' IS DISTINCT FROM v_wp::text
    OR p_snapshot->>'evidence' IS DISTINCT FROM 'absent_from_complete_public_list'
 THEN RAISE EXCEPTION 'ARBW_TX08_COMPLETE_LIST_REQUIRED'; END IF;
 v_digest:=encode(sha256(convert_to(p_snapshot::text,'UTF8')),'hex');
 INSERT INTO arbw.search_suppression AS s(article_id,reason_code,suppressed_at,execution_id)
 VALUES(p_article_id,'complete_deleted',clock_timestamp(),p_execution)
 ON CONFLICT ON CONSTRAINT search_suppression_pkey DO UPDATE
 SET reason_code='complete_deleted',suppressed_at=clock_timestamp(),execution_id=p_execution;
 INSERT INTO arbw.event_log(execution_id,article_id,component_code,function_id,
 event_code,result_code,stage,safe_detail)
 VALUES(p_execution,p_article_id,'CMP-06','TX-08','exclusion_suppressed',
 'SUCCESS','TX-08',jsonb_build_object('snapshot_sha256',v_digest));
 article_id:=p_article_id::text;outcome_code:='SUPPRESSED';RETURN NEXT;
END;
$arbw_tx08$;

CREATE OR REPLACE FUNCTION arbw.tx09_finalize_out_of_scope(
    p_execution uuid,p_article_id bigint,p_token uuid,p_snapshot jsonb
) RETURNS TABLE(article_id text,outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER AS $arbw_tx09$
DECLARE v_wp bigint;v_account bigint;v_digest text;
BEGIN
 PERFORM 1 FROM arbw.sync_run r WHERE r.execution_id=p_execution
   AND r.result_code='RUNNING' AND r.ended_at IS NULL FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_RUN_NOT_ACTIVE'; END IF;
 SELECT a.wp_post_id,a.account_id INTO v_wp,v_account FROM arbw.article a
 JOIN arbw.article_lock l USING(article_id)
 WHERE a.article_id=p_article_id AND l.owner_execution_id=p_execution
   AND l.owner_token=p_token FOR UPDATE OF a,l;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_NOT_OWNER'; END IF;
 PERFORM 1 FROM arbw.article_state s WHERE s.article_id=p_article_id
   AND s.state_code IN ('ST-01','ST-03','ST-04','ST-05','ST-06') FOR UPDATE OF s;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_STATE_NOT_ELIGIBLE'; END IF;
 PERFORM 1 FROM arbw.search_suppression s
 WHERE s.article_id=p_article_id AND s.reason_code='complete_deleted'
 AND s.execution_id=p_execution FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_SUPPRESSION_MISSING'; END IF;
 IF jsonb_typeof(p_snapshot) IS DISTINCT FROM 'object'
    OR (SELECT count(*) FROM jsonb_object_keys(
      CASE WHEN jsonb_typeof(p_snapshot)='object' THEN p_snapshot ELSE '{}'::jsonb END
    ))<>4
    OR NOT COALESCE(p_snapshot ?& ARRAY['request_id','account_id','wp_post_id','evidence'],false)
    OR p_snapshot->>'request_id' IS DISTINCT FROM p_execution::text
    OR p_snapshot->>'account_id' IS DISTINCT FROM v_account::text
    OR p_snapshot->>'wp_post_id' IS DISTINCT FROM v_wp::text
    OR p_snapshot->>'evidence' IS DISTINCT FROM 'absent_from_complete_public_list'
 THEN RAISE EXCEPTION 'ARBW_TX09_COMPLETE_LIST_REQUIRED'; END IF;
 v_digest:=encode(sha256(convert_to(p_snapshot::text,'UTF8')),'hex');
 PERFORM 1 FROM arbw.event_log e WHERE e.execution_id=p_execution
 AND e.article_id=p_article_id AND e.event_code='exclusion_suppressed'
 AND e.stage='TX-08' AND e.event_id=(
   SELECT MAX(latest.event_id) FROM arbw.event_log latest
   WHERE latest.execution_id=p_execution AND latest.article_id=p_article_id
   AND latest.event_code='exclusion_suppressed' AND latest.stage='TX-08'
 ) AND e.safe_detail->>'snapshot_sha256'=v_digest;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_EVIDENCE_MISMATCH'; END IF;
 UPDATE arbw.article a SET baseline_exists=false,baseline_post_type=NULL,
 baseline_status=NULL,baseline_modified_at=NULL,last_synced_at=clock_timestamp(),
 updated_at=clock_timestamp() WHERE a.article_id=p_article_id;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_ARTICLE_CHANGED'; END IF;
 UPDATE arbw.article_state s SET state_code='ST-06',phase_code=NULL,
 publication_code='PUB-03',failed_phase_code=NULL,last_error_id=NULL,
 state_updated_at=clock_timestamp(),version=s.version+1 WHERE s.article_id=p_article_id;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_STATE_CHANGED'; END IF;
 DELETE FROM arbw.article_lock l WHERE l.article_id=p_article_id
 AND l.owner_execution_id=p_execution AND l.owner_token=p_token;
 IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_UNLOCK_FAILED'; END IF;
 INSERT INTO arbw.event_log(execution_id,article_id,component_code,function_id,
 event_code,result_code,stage,safe_detail)
 VALUES(p_execution,p_article_id,'CMP-06','TX-09','exclusion_finalized','SUCCESS',
 'TX-09','{}'::jsonb);
 article_id:=p_article_id::text;outcome_code:='EXCLUDED';RETURN NEXT;
END;
$arbw_tx09$;

REVOKE ALL ON FUNCTION arbw.reconcile_if02_generation(uuid,bigint,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.reconcile_if02_generation(uuid,bigint,bigint,jsonb) TO db_sync;
REVOKE ALL ON FUNCTION arbw.tx08_suppress_out_of_scope(uuid,bigint,uuid,jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION arbw.tx09_finalize_out_of_scope(uuid,bigint,uuid,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.tx08_suppress_out_of_scope(uuid,bigint,uuid,jsonb) TO db_sync;
GRANT EXECUTE ON FUNCTION arbw.tx09_finalize_out_of_scope(uuid,bigint,uuid,jsonb) TO db_sync;
