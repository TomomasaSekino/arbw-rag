-- One transaction: owner-aware ST-04 terminal and redacted ND-SYNC-036 event.
-- Never log article text, title, URL, vectors, raw errors, or credentials.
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
              AND (s.state_code<>'ST-02'
                   OR s.last_execution_id=p_execution);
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

-- A compensating IF-02 release is stricter than the generic owner-run
-- failure terminal: it requires the original article owner's opaque token.
-- The token is never included in event_log or safe_detail.
CREATE OR REPLACE FUNCTION arbw.record_safe_if02_cleanup(
    p_execution uuid,p_wp_post_id bigint,p_owner_token uuid
) RETURNS TABLE(article_id text,outcome_code text,event_id text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_safe_if02_cleanup$
BEGIN
    IF p_execution IS NULL OR p_wp_post_id IS NULL
       OR p_wp_post_id <= 0 OR p_owner_token IS NULL THEN
        RAISE EXCEPTION 'ARBW_IF02_CLEANUP_OWNER_INVALID';
    END IF;
    PERFORM 1
    FROM arbw.article_lock l
    JOIN arbw.article a ON a.article_id=l.article_id
    WHERE a.wp_post_id=p_wp_post_id
      AND l.owner_execution_id=p_execution
      AND l.owner_token=p_owner_token
    FOR UPDATE OF l;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_IF02_CLEANUP_OWNER_INVALID';
    END IF;
    RETURN QUERY SELECT f.article_id,f.outcome_code,f.event_id
    FROM arbw.record_safe_candidate_failure(
        p_execution,p_wp_post_id,'IF-02','ERR-03'
    ) AS f;
END;
$arbw_safe_if02_cleanup$;

REVOKE ALL ON FUNCTION arbw.record_safe_if02_cleanup(uuid,bigint,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.record_safe_if02_cleanup(uuid,bigint,uuid) TO db_sync;

REVOKE ALL ON FUNCTION arbw.record_safe_candidate_failure(uuid,bigint,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.record_safe_candidate_failure(uuid,bigint,text,text) TO db_sync;


-- Upgrade IF-02 failed completion without rewriting applied migration 0003.
CREATE OR REPLACE FUNCTION arbw.finish_if02_article(
    p_execution uuid,
    p_article_id bigint,
    p_owner_token uuid,
    p_outcome text,
    p_snapshot jsonb
) RETURNS TABLE(article_id text, outcome_code text, generation_id text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_if02_finish$
DECLARE
    v_wp_id bigint;
    v_gen_id bigint;
    v_a jsonb;
    v_modified timestamptz;
    v_post_date timestamptz;
    v_trigger text;
BEGIN
    IF p_outcome IS NULL
       OR p_outcome NOT IN ('in_scope','out_of_scope','failed') THEN
        RAISE EXCEPTION 'ARBW_IF02_OUTCOME_INVALID';
    END IF;

    PERFORM 1 FROM arbw.sync_run AS r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_IF02_INACTIVE_RUN';
    END IF;

    -- Lock the owned lease ROW for this transaction. A wrong/replaced token
    -- never stages work and cannot unlock a concurrent operator.
    SELECT a.wp_post_id INTO STRICT v_wp_id
    FROM arbw.article_lock AS l
    JOIN arbw.article AS a ON a.article_id=l.article_id
    WHERE l.article_id=p_article_id
      AND l.owner_execution_id=p_execution
      AND l.owner_token=p_owner_token
    FOR UPDATE OF l;

    -- Revision 0009: failed IF-02 must never release the owner without
    -- atomically recording ST-04, failed_phase, retry_count and safe event.
    -- This call also deletes only the lease held by this execution. A broken
    -- event insert or article state update rolls back the whole transaction.
    IF p_outcome='failed' THEN
        IF p_snapshot IS NOT NULL THEN
            RAISE EXCEPTION 'ARBW_IF02_UNEXPECTED_PAYLOAD';
        END IF;
        PERFORM 1 FROM arbw.record_safe_candidate_failure(
            p_execution,v_wp_id,'IF-02','ERR-03'
        );
        article_id:=p_article_id::text;
        outcome_code:='ERROR';
        generation_id:=NULL;
        RETURN NEXT;
        RETURN;
    END IF;

    IF p_outcome='in_scope' THEN
        -- Snapshot must be the strict IF-02 JS normalized result, not raw SSH
        -- or a user-provided WordPress JSON blob.
        -- JSONB absent keys produce SQL NULL, not FALSE. PL/pgSQL IF would
        -- silently accept an all-NULL disjunction. Require both exact key
        -- sets and null-safe comparisons before associating a body with the
        -- locked article.
        IF jsonb_typeof(p_snapshot) IS DISTINCT FROM 'object'
           OR (SELECT count(*) FROM jsonb_object_keys(
                 CASE WHEN jsonb_typeof(p_snapshot) = 'object'
                      THEN p_snapshot ELSE '{}'::jsonb END
              )) <> 4
           OR NOT COALESCE(p_snapshot ?& ARRAY[
               'request_id','wp_post_id','recheck_status','article'
              ], FALSE)
           OR p_snapshot->>'request_id' IS DISTINCT FROM p_execution::text
           OR p_snapshot->>'wp_post_id' IS DISTINCT FROM v_wp_id::text
           OR p_snapshot->>'recheck_status' IS DISTINCT FROM 'in_scope'
           OR jsonb_typeof(p_snapshot->'article') IS DISTINCT FROM 'object'
        THEN
            RAISE EXCEPTION 'ARBW_IF02_SNAPSHOT_INVALID';
        END IF;
        v_a := p_snapshot->'article';
        IF (SELECT count(*) FROM jsonb_object_keys(v_a)) <> 7
           OR NOT (v_a ?& ARRAY[
               'post_title','post_content','url','post_modified_gmt',
               'post_date_gmt','category_ids','tag_ids'
              ])
           OR jsonb_typeof(v_a->'post_title') IS DISTINCT FROM 'string'
           OR jsonb_typeof(v_a->'post_content') IS DISTINCT FROM 'string'
           OR jsonb_typeof(v_a->'url') IS DISTINCT FROM 'string'
           OR jsonb_typeof(v_a->'post_modified_gmt') IS DISTINCT FROM 'string'
           OR jsonb_typeof(v_a->'category_ids') IS DISTINCT FROM 'array'
           OR jsonb_typeof(v_a->'tag_ids') IS DISTINCT FROM 'array'
           OR (jsonb_typeof(v_a->'post_date_gmt') IS DISTINCT FROM 'string'
               AND jsonb_typeof(v_a->'post_date_gmt') IS DISTINCT FROM 'null')
           OR COALESCE(
               (v_a->>'url') !~* '^https?://[^ /@?#]+($|[/?#])', TRUE
              )
        THEN
            RAISE EXCEPTION 'ARBW_IF02_SNAPSHOT_INVALID';
        END IF;
        IF EXISTS(
            SELECT 1 FROM jsonb_array_elements(v_a->'category_ids') AS t(id)
            WHERE jsonb_typeof(t.id)<>'string'
               OR (t.id #>> '{}') !~ '^[1-9][0-9]*$'
        ) OR EXISTS(
            SELECT 1 FROM jsonb_array_elements(v_a->'tag_ids') AS t(id)
            WHERE jsonb_typeof(t.id)<>'string'
               OR (t.id #>> '{}') !~ '^[1-9][0-9]*$'
        ) THEN
            RAISE EXCEPTION 'ARBW_IF02_TERMS_INVALID';
        END IF;
        -- ISO-UTC was already checked by IF-02 PHP and JS. Conversion errors
        -- still abort this whole DB transaction without dropping the lock.
        v_modified := (v_a->>'post_modified_gmt')::timestamp AT TIME ZONE 'UTC';
        IF jsonb_typeof(v_a->'post_date_gmt')='string' THEN
            v_post_date := (v_a->>'post_date_gmt')::timestamp AT TIME ZONE 'UTC';
        ELSE
            v_post_date := NULL;
        END IF;

        -- Never replace an already-open generation or overwrite a published
        -- generation; PR #82 is not a publication or suppression workflow.
        IF EXISTS(
            SELECT 1 FROM arbw.generation
            WHERE arbw.generation.article_id=p_article_id AND published_at IS NULL
        ) THEN
            RAISE EXCEPTION 'ARBW_IF02_OPEN_GENERATION';
        END IF;
        SELECT CASE WHEN baseline_exists THEN 'updated' ELSE 'added' END
        INTO v_trigger FROM arbw.article WHERE arbw.article.article_id=p_article_id;

        INSERT INTO arbw.generation AS g(article_id,trigger_code,created_by_execution_id)
        VALUES(p_article_id,v_trigger,p_execution) RETURNING g.generation_id INTO v_gen_id;

        INSERT INTO arbw.generation_metadata (
            generation_id,title,source_url,category_ids,tag_ids,
            wp_modified_at,wp_published_at,fetched_post_type,fetched_status
        ) VALUES (
            v_gen_id,v_a->>'post_title',v_a->>'url',
            v_a->'category_ids',v_a->'tag_ids',v_modified,v_post_date,
            'post','publish'
        );
        INSERT INTO arbw.generation_work (
            generation_id,raw_body,source_snapshot,content_sha256
        ) VALUES (
            v_gen_id,v_a->>'post_content',
            jsonb_build_object(
                'wp_post_id',v_wp_id::text,
                'post_modified_gmt',v_a->>'post_modified_gmt'
            ),
            encode(sha256(convert_to(v_a->>'post_content','UTF8')),'hex')
        );

        UPDATE arbw.article_state AS s
        SET state_code='ST-02',phase_code='PH-2',
            last_execution_id=p_execution,
            state_updated_at=clock_timestamp(),version=s.version+1
        WHERE s.article_id=p_article_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ARBW_IF02_STATE_MISSING';
        END IF;

        outcome_code:='DEFERRED'; -- Not yet normalized, embedded or published.
        generation_id:=v_gen_id::text;
    ELSE
        IF p_snapshot IS NOT NULL THEN
            RAISE EXCEPTION 'ARBW_IF02_UNEXPECTED_PAYLOAD';
        END IF;
        -- No exclusion, article state, or publication change here.
        outcome_code:= CASE WHEN p_outcome='failed' THEN 'ERROR' ELSE 'DEFERRED' END;
        generation_id:=NULL;
    END IF;

    DELETE FROM arbw.article_lock AS l
    WHERE l.article_id=p_article_id
      AND l.owner_execution_id=p_execution AND l.owner_token=p_owner_token;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_IF02_LOCK_RELEASE_FAILED';
    END IF;

    article_id:=p_article_id::text;
    RETURN NEXT;
END;
$arbw_if02_finish$;
