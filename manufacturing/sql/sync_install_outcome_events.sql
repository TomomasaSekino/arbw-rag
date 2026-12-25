-- Migration 0013: only safe event_log completion for proven missing outcomes.
-- CI Run #43797918731 reproduced missing ERROR(ingress_failed), EMPTY and
-- DEFERRED outcomes in process_sync_candidate_lifecycle. This is the latest
-- active definition of this function from 0011; 0012 does not override it.
-- No changes to candidacy, lock acquisition, snapshots, publication or recovery.
-- UPDATED/EXCLUDED/SKIPPED and other ERROR events continue unchanged.
CREATE OR REPLACE FUNCTION arbw.process_sync_candidate_lifecycle(
    p_execution_id uuid,
    p_account_id bigint,
    p_wp_post_id bigint,
    p_difference_type text
)
RETURNS TABLE (wp_post_id text, outcome_code text)
LANGUAGE plpgsql
SECURITY INVOKER
AS $arbw_candidate_lifecycle$
DECLARE
    v_article_id bigint;
    v_token uuid;
BEGIN
    IF p_account_id IS NULL OR NOT EXISTS (
        SELECT 1 FROM arbw.account WHERE account_id=p_account_id
    ) THEN RAISE EXCEPTION 'ARBW_ACCOUNT_UNKNOWN'; END IF;
    -- The 'empty' sentinel guarantees an empty candidate inventory still
    -- reaches the finalizer through n8n's one-item loop.
    -- Invalid IF-01/DB input is normalized into a *failure* sentinel only
    -- after the strict candidate parser has rejected it. Preserve the run
    -- record and report ERROR without creating an article or lock.
    IF p_difference_type = 'ingress_failed' AND p_wp_post_id IS NULL THEN
        PERFORM 1 FROM arbw.sync_run AS r
        WHERE r.execution_id = p_execution_id
          AND r.result_code = 'RUNNING' AND r.ended_at IS NULL
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ARBW_SYNC_INACTIVE_RUN';
        END IF;
        wp_post_id := NULL;
        INSERT INTO arbw.event_log(
          execution_id,article_id,component_code,function_id,event_code,
          result_code,stage,safe_detail
        ) VALUES (
          p_execution_id,NULL,'CMP-06','STAT-03','sync_ingress_failed',
          'ERROR','SYNC','{}'::jsonb
        );
        outcome_code := 'ERROR';
        RETURN NEXT;
        RETURN;
    END IF;

    IF p_difference_type = 'empty' AND p_wp_post_id IS NULL THEN
        PERFORM 1 FROM arbw.sync_run AS r
        WHERE r.execution_id = p_execution_id
          AND r.result_code = 'RUNNING' AND r.ended_at IS NULL
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ARBW_SYNC_INACTIVE_RUN';
        END IF;
        wp_post_id := NULL;
        INSERT INTO arbw.event_log(
          execution_id,article_id,component_code,function_id,event_code,
          result_code,stage,safe_detail
        ) VALUES (
          p_execution_id,NULL,'CMP-06','STAT-03','sync_empty',
          'EMPTY','SYNC','{}'::jsonb
        );
        outcome_code := 'EMPTY';
        RETURN NEXT;
        RETURN;
    END IF;

    IF p_wp_post_id IS NULL OR p_wp_post_id <= 0
       OR p_difference_type IS NULL
       OR p_difference_type NOT IN (
            'unchanged', 'upsert', 'resume_candidate', 'in_progress',
            'complete_deleted', 'existing_out_of_scope'
       )
    THEN
        RAISE EXCEPTION 'ARBW_SYNC_INVALID_CANDIDATE';
    END IF;

    -- Hold a lock on the owning run row until commit; its finalizer obtains
    -- FOR UPDATE and therefore cannot finish during any article processing.
    PERFORM 1
    FROM arbw.sync_run AS r
    WHERE r.execution_id = p_execution_id
      AND r.result_code = 'RUNNING' AND r.ended_at IS NULL
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_SYNC_INACTIVE_RUN';
    END IF;

    IF p_difference_type = 'unchanged' THEN
        wp_post_id := p_wp_post_id::text;
        outcome_code := 'UNCHANGED';
        RETURN NEXT;
        RETURN;
    END IF;

    -- ST-02 requires a separate owner/heartbeat/stale decision. Never
    -- automatically reclaim it merely because the inventory was unchanged.
    IF p_difference_type = 'in_progress' THEN
        wp_post_id := p_wp_post_id::text;
        INSERT INTO arbw.event_log(
          execution_id,article_id,component_code,function_id,event_code,
          result_code,stage,safe_detail
        ) VALUES (
          p_execution_id,NULL,'CMP-06','STAT-03','sync_deferred',
          'DEFERRED','SYNC','{}'::jsonb
        );
        outcome_code := 'DEFERRED';
        RETURN NEXT;
        RETURN;
    END IF;

    -- Atomic Data SQL-01 equivalent: create article and article_state in
    -- the same statement. A failure rolls back both, not just the state row.
    WITH article_upsert AS (
        INSERT INTO arbw.article (account_id,wp_post_id)
        VALUES (p_account_id,p_wp_post_id)
        ON CONFLICT ON CONSTRAINT article_account_wp_post_id_key
        DO UPDATE SET updated_at = arbw.article.updated_at
        RETURNING article_id
    ), state_created AS (
        INSERT INTO arbw.article_state (article_id)
        SELECT article_id FROM article_upsert
        ON CONFLICT (article_id) DO NOTHING
        RETURNING article_id
    )
    SELECT article_id INTO STRICT v_article_id FROM article_upsert;

    -- Same eligibility semantics as sync_acquire_article_lock.sql.
    -- Another execution's lock is never stolen or automatically cleared.
    INSERT INTO arbw.article_lock(
        article_id, owner_execution_id, owner_token
    )
    VALUES (v_article_id, p_execution_id, gen_random_uuid())
    ON CONFLICT (article_id) DO NOTHING
    RETURNING owner_token INTO v_token;

    IF v_token IS NULL THEN
        INSERT INTO arbw.event_log(
            execution_id, article_id, component_code, function_id,
            event_code, result_code, stage, safe_detail
        ) VALUES (
            p_execution_id, v_article_id, 'CMP-06', 'STAT-03',
            'lock_skipped', 'SKIPPED', 'ND-SYNC-012', '{}'::jsonb
        );
        wp_post_id := p_wp_post_id::text;
        outcome_code := 'SKIPPED';
        RETURN NEXT;
        RETURN;
    END IF;

    -- IF-02 live WordPress recheck + generation/suppression transactions
    -- have NOT been implemented. Do not claim the candidate synchronized.
    -- Release the owner-token lock before reporting a deferred result.
    DELETE FROM arbw.article_lock
    WHERE article_id = v_article_id AND owner_token = v_token;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_SYNC_LOCK_RELEASE_FAILED';
    END IF;

    wp_post_id := p_wp_post_id::text;
    INSERT INTO arbw.event_log(
      execution_id,article_id,component_code,function_id,event_code,
      result_code,stage,safe_detail
    ) VALUES (
      p_execution_id,v_article_id,'CMP-06','STAT-03','sync_deferred',
      'DEFERRED','SYNC','{}'::jsonb
    );
    outcome_code := 'DEFERRED';
    RETURN NEXT;
    RETURN;
EXCEPTION WHEN OTHERS THEN
    -- PL/pgSQL EXCEPTION rolls back the block's writes, including any lock
    -- acquired in this invocation. No raw SQL/user data in the error string.
    RAISE EXCEPTION 'ARBW_SYNC_CANDIDATE_FAILED';
END;
$arbw_candidate_lifecycle$;

REVOKE ALL ON FUNCTION arbw.process_sync_candidate_lifecycle(uuid,bigint,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.process_sync_candidate_lifecycle(uuid,bigint,bigint,text) TO db_sync;
