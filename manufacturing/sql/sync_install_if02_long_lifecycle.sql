-- IF-02 / TX-02 / LOCK-04/07 / TX-04: durable owner-token lifecycle.
-- These functions are installed ONLY by versioned migration 0003.
-- Postgres statement transactions are short; the article_lock ROW persists
-- across WP-CLI SSH and is owner-checked on every write or heartbeat.
-- Nothing here publishes a generation or alters search suppression.

CREATE OR REPLACE FUNCTION arbw.begin_if02_article(
    p_execution uuid, p_wp_post_id bigint
) RETURNS TABLE(article_id text, owner_token text, outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_if02_begin$
DECLARE
    v_article_id bigint;
    v_token uuid;
BEGIN
    IF p_wp_post_id IS NULL OR p_wp_post_id <= 0 THEN
        RAISE EXCEPTION 'ARBW_IF02_INVALID_ARTICLE';
    END IF;
    -- The terminal run function takes FOR UPDATE. This FOR SHARE serializes
    -- the begin operation with terminalization even under concurrent sessions.
    PERFORM 1 FROM arbw.sync_run AS r
    WHERE r.execution_id = p_execution AND r.result_code = 'RUNNING'
      AND r.ended_at IS NULL
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_IF02_INACTIVE_RUN';
    END IF;

    WITH created AS (
        INSERT INTO arbw.article AS a(wp_post_id) VALUES(p_wp_post_id)
        ON CONFLICT ON CONSTRAINT article_wp_post_id_key
        DO UPDATE SET updated_at = a.updated_at
        RETURNING a.article_id
    ), state_added AS (
        INSERT INTO arbw.article_state AS st(article_id)
        SELECT created.article_id FROM created
        ON CONFLICT ON CONSTRAINT article_state_pkey DO NOTHING
        RETURNING st.article_id
    )
    SELECT created.article_id INTO STRICT v_article_id FROM created;

    -- Do not steal existing owners. ON CONFLICT DO NOTHING blocks until an
    -- uncommitted insert resolves; this is NOT a nonblocking SKIP guarantee.
    INSERT INTO arbw.article_lock AS l(article_id,owner_execution_id,owner_token)
    VALUES(v_article_id,p_execution,gen_random_uuid())
    ON CONFLICT ON CONSTRAINT article_lock_pkey DO NOTHING
    RETURNING l.owner_token INTO v_token;
    IF v_token IS NULL THEN
        INSERT INTO arbw.event_log (
            execution_id,article_id,component_code,function_id,event_code,
            result_code,stage,safe_detail
        ) VALUES (
            p_execution,v_article_id,'CMP-06','STAT-03','lock_skipped',
            'SKIPPED','IF-02','{}'::jsonb
        );
        article_id := v_article_id::text;
        owner_token := NULL;
        outcome_code := 'SKIPPED';
    ELSE
        article_id := v_article_id::text;
        owner_token := v_token::text;
        outcome_code := 'READY';
    END IF;
    RETURN NEXT;
END;
$arbw_if02_begin$;

CREATE OR REPLACE FUNCTION arbw.heartbeat_if02_article(
    p_execution uuid, p_article_id bigint, p_owner_token uuid
) RETURNS TABLE(article_id text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_if02_heartbeat$
BEGIN
    PERFORM 1 FROM arbw.sync_run AS r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL
    FOR SHARE;
    IF NOT FOUND THEN RETURN; END IF;

    RETURN QUERY UPDATE arbw.article_lock AS l
    SET heartbeat_at=clock_timestamp()
    WHERE l.article_id=p_article_id
      AND l.owner_execution_id=p_execution
      AND l.owner_token=p_owner_token
    RETURNING l.article_id::text;
END;
$arbw_if02_heartbeat$;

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

REVOKE ALL ON FUNCTION arbw.begin_if02_article(uuid,bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION arbw.heartbeat_if02_article(uuid,bigint,uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION arbw.finish_if02_article(uuid,bigint,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.begin_if02_article(uuid,bigint) TO db_sync;
GRANT EXECUTE ON FUNCTION arbw.heartbeat_if02_article(uuid,bigint,uuid) TO db_sync;
GRANT EXECUTE ON FUNCTION arbw.finish_if02_article(uuid,bigint,uuid,text,jsonb) TO db_sync;
