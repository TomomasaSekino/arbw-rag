-- 0010 successor: same safe-failure contract; current owner may fail inherited ST-02.
-- Release is execution-scoped by design; token-checked release is record_safe_if02_cleanup (0009).
CREATE OR REPLACE FUNCTION arbw.record_safe_candidate_failure(
    p_execution uuid,p_wp_post_id bigint,p_stage text,p_error_id text
) RETURNS TABLE(article_id text,outcome_code text,event_id text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_safe_failure$
DECLARE
    v_article bigint;
    v_lease bigint;
    v_owned_count bigint;
    v_event bigint;
BEGIN
    IF p_execution IS NULL OR p_stage IS NULL OR p_error_id IS NULL
       OR (p_stage,p_error_id) NOT IN (
       ('IF-02','ERR-03'),('TX-05','ERR-05'),
       ('TX-06','ERR-06'),('TX-07','ERR-07'),
       ('TX-08/09','ERR-08')
    ) THEN
       RAISE EXCEPTION 'ARBW_SAFE_FAILURE_INPUT_INVALID';
    END IF;
    PERFORM 1 FROM arbw.sync_run r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN
       RAISE EXCEPTION 'ARBW_SAFE_FAILURE_RUN_NOT_ACTIVE';
    END IF;
    IF p_wp_post_id IS NOT NULL THEN
        IF p_wp_post_id<=0 THEN
            RAISE EXCEPTION 'ARBW_SAFE_FAILURE_ARTICLE_INVALID';
        END IF;
        SELECT a.article_id INTO v_article
        FROM arbw.article a WHERE a.wp_post_id=p_wp_post_id;
    END IF;

    -- Corrupted item lineage: recover at most ONE lock demonstrably owned by
    -- this execution. Even if a candidate ID resolves to another article, the
    -- known owned lease is more authoritative. Never steal a foreign lease.
    SELECT count(*),min(l.article_id) INTO v_owned_count,v_lease
    FROM arbw.article_lock l WHERE l.owner_execution_id=p_execution;
    IF v_owned_count=1 THEN v_article:=v_lease; END IF;

    IF v_article IS NOT NULL THEN
        v_lease:=NULL;
        SELECT l.article_id INTO v_lease FROM arbw.article_lock l
        WHERE l.article_id=v_article AND l.owner_execution_id=p_execution
        FOR UPDATE OF l;
        IF v_lease IS NOT NULL THEN
            UPDATE arbw.article_state s SET
                state_code='ST-04',phase_code=COALESCE(s.phase_code,'PH-1'),
                failed_phase_code=COALESCE(s.phase_code,'PH-1'),
                last_error_id=p_error_id,last_execution_id=p_execution,
                retry_count=s.retry_count+1,
                state_updated_at=clock_timestamp(),version=s.version+1
            WHERE s.article_id=v_article
              AND s.state_code IN ('ST-01','ST-02','ST-04')
              ; -- The current lock owner, not prior state lineage, authorizes failure.
            IF NOT FOUND THEN
                RAISE EXCEPTION 'ARBW_SAFE_FAILURE_STATE_NOT_OWNED';
            END IF;
            DELETE FROM arbw.article_lock l
            WHERE l.article_id=v_article AND l.owner_execution_id=p_execution;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'ARBW_SAFE_FAILURE_OWNER_RELEASE_FAILED';
            END IF;
        ELSE
            -- IF-02 successful PH-2 staging has already released its lease.
            -- A new/other owner or published generation may not be mutated.
            UPDATE arbw.article_state s SET
                state_code='ST-04',
                failed_phase_code=COALESCE(s.phase_code,'PH-1'),
                phase_code=COALESCE(s.phase_code,'PH-1'),
                last_error_id=p_error_id,
                retry_count=s.retry_count+1,
                state_updated_at=clock_timestamp(),version=s.version+1
            WHERE s.article_id=v_article AND s.state_code='ST-02'
              AND s.last_execution_id=p_execution
              AND NOT EXISTS (SELECT 1 FROM arbw.article_lock l
                              WHERE l.article_id=v_article);
        END IF;
    END IF;

    INSERT INTO arbw.event_log AS e (
        execution_id,request_id,article_id,component_code,function_id,
        event_code,result_code,error_id,stage,safe_detail
    ) VALUES (
        p_execution,p_execution,v_article,'CMP-06','ND-SYNC-036',
        'candidate_failed','ERROR',p_error_id,p_stage,'{}'::jsonb
    ) RETURNING e.event_id INTO v_event;
    article_id:=v_article::text;
    outcome_code:='ERROR';
    event_id:=v_event::text;
    RETURN NEXT;
END;
$arbw_safe_failure$;
