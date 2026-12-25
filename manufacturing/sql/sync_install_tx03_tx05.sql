-- ND-SYNC-037/038/041 and Data TX-03/TX-05: verified PH-2 resume.
-- None of these functions publishes, suppresses, overwrites older work or
-- silently takes over an ST-02 owned by another execution.
-- Migration 0004 installs these under db_owner; runtime role db_sync EXECUTE.

CREATE OR REPLACE FUNCTION arbw.resume_if02_generation(
    p_execution uuid, p_wp_post_id bigint, p_snapshot jsonb
) RETURNS TABLE(article_id text, owner_token text, generation_id text,
                phase_code text, outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_resume$
DECLARE
    v_article_id bigint;
    v_state text;
    v_phase text;
    v_failed_phase text;
    v_last_run uuid;
    v_token uuid;
    v_generation bigint;
    v_metadata arbw.generation_metadata%ROWTYPE;
    v_work arbw.generation_work%ROWTYPE;
    v_a jsonb;
    v_modified timestamptz;
    v_post_date timestamptz;
BEGIN
    IF p_wp_post_id IS NULL OR p_wp_post_id <= 0 THEN
        RAISE EXCEPTION 'ARBW_RESUME_INVALID_ARTICLE';
    END IF;
    -- Serializes with finish_sync_run_guarded. No run row may be finalized
    -- between checking its state and acquiring our durable owner lock.
    PERFORM 1 FROM arbw.sync_run AS r
    WHERE r.execution_id=p_execution
      AND r.result_code='RUNNING' AND r.ended_at IS NULL
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_RESUME_INACTIVE_RUN';
    END IF;

    SELECT a.article_id,s.state_code,s.phase_code,s.failed_phase_code,
           s.last_execution_id
    INTO v_article_id,v_state,v_phase,v_failed_phase,v_last_run
    FROM arbw.article AS a
    JOIN arbw.article_state AS s ON s.article_id=a.article_id
    WHERE a.wp_post_id=p_wp_post_id
    FOR UPDATE OF a,s;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_RESUME_STATE_MISSING';
    END IF;

    -- ST-02 is legal only within its own still-RUNNING execution.
    -- A different execution must never treat this as an implicit stale
    -- takeover. TR-14 is separately gated on approved STALLED_THRESHOLD.
    IF v_state='ST-02' THEN
        IF v_phase IS DISTINCT FROM 'PH-2'
           OR v_last_run IS DISTINCT FROM p_execution THEN
            RAISE EXCEPTION 'ARBW_RESUME_ST02_RECOVERY_NOT_APPROVED';
        END IF;
    ELSIF v_state IN ('ST-04','ST-05') THEN
        IF v_phase IS DISTINCT FROM 'PH-2'
           OR v_failed_phase IS DISTINCT FROM 'PH-2'
           OR v_last_run IS NULL THEN
            RAISE EXCEPTION 'ARBW_RESUME_PHASE_NOT_ELIGIBLE';
        END IF;
        IF v_last_run IS DISTINCT FROM p_execution AND NOT EXISTS (
            SELECT 1 FROM arbw.sync_run r
            WHERE r.execution_id=v_last_run AND r.result_code<>'RUNNING'
              AND r.ended_at IS NOT NULL
        ) THEN
            RAISE EXCEPTION 'ARBW_RESUME_PREVIOUS_OWNER_ACTIVE';
        END IF;
    ELSE
        RAISE EXCEPTION 'ARBW_RESUME_STATE_NOT_ELIGIBLE';
    END IF;

    INSERT INTO arbw.article_lock AS l (
        article_id,owner_execution_id,owner_token
    ) VALUES (v_article_id,p_execution,gen_random_uuid())
    ON CONFLICT ON CONSTRAINT article_lock_pkey DO NOTHING
    RETURNING l.owner_token INTO v_token;
    IF v_token IS NULL THEN
        INSERT INTO arbw.event_log (
            execution_id,article_id,component_code,function_id,event_code,
            result_code,stage,safe_detail
        ) VALUES (
            p_execution,v_article_id,'CMP-06','STAT-03','lock_skipped',
            'SKIPPED','TX-03','{}'::jsonb
        );
        article_id:=v_article_id::text;
        owner_token:=NULL;
        generation_id:=NULL;
        phase_code:=NULL;
        outcome_code:='SKIPPED';
        RETURN NEXT;
        RETURN;
    END IF;

    -- This input is the output of IF-02's fixed PHP + strict n8n parser.
    -- JSON absent keys are SQL NULL and MUST NOT pass a boolean IF.
    IF jsonb_typeof(p_snapshot) IS DISTINCT FROM 'object'
       OR (SELECT count(*) FROM jsonb_object_keys(
           CASE WHEN jsonb_typeof(p_snapshot)='object'
                THEN p_snapshot ELSE '{}'::jsonb END
       )) <> 4
       OR NOT COALESCE(p_snapshot ?& ARRAY[
           'request_id','wp_post_id','recheck_status','article'
       ],FALSE)
       OR p_snapshot->>'request_id' IS DISTINCT FROM p_execution::text
       OR p_snapshot->>'wp_post_id' IS DISTINCT FROM p_wp_post_id::text
       OR p_snapshot->>'recheck_status' IS DISTINCT FROM 'in_scope'
       OR jsonb_typeof(p_snapshot->'article') IS DISTINCT FROM 'object'
    THEN
        RAISE EXCEPTION 'ARBW_RESUME_SNAPSHOT_INVALID';
    END IF;
    v_a:=p_snapshot->'article';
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
       OR jsonb_typeof(v_a->'post_date_gmt')
          NOT IN ('string','null')
       OR COALESCE((v_a->>'url') !~* '^https?://[^ /@?#]+($|[/?#])',TRUE)
    THEN
        RAISE EXCEPTION 'ARBW_RESUME_SNAPSHOT_INVALID';
    END IF;
    -- Timestamp casting also validates malformed values; fail closed.
    v_modified:=(v_a->>'post_modified_gmt')::timestamp AT TIME ZONE 'UTC';
    v_post_date:=CASE WHEN jsonb_typeof(v_a->'post_date_gmt')='string'
                    THEN (v_a->>'post_date_gmt')::timestamp AT TIME ZONE 'UTC'
                    ELSE NULL END;

    SELECT g.generation_id INTO v_generation
    FROM arbw.generation AS g
    WHERE g.article_id=v_article_id AND g.published_at IS NULL
    FOR UPDATE OF g;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_RESUME_OPEN_GENERATION_MISSING';
    END IF;
    SELECT * INTO v_metadata FROM arbw.generation_metadata AS m
    WHERE m.generation_id=v_generation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_RESUME_METADATA_MISSING';
    END IF;
    SELECT * INTO v_work FROM arbw.generation_work AS w
    WHERE w.generation_id=v_generation;
    IF NOT FOUND
       OR v_work.content_sha256 IS DISTINCT FROM
           encode(sha256(convert_to(v_work.raw_body,'UTF8')),'hex')
       OR v_work.source_snapshot->>'wp_post_id'
            IS DISTINCT FROM p_wp_post_id::text
       OR v_work.source_snapshot->>'post_modified_gmt'
            IS DISTINCT FROM v_a->>'post_modified_gmt'
    THEN
        RAISE EXCEPTION 'ARBW_RESUME_WORK_INVALID';
    END IF;

    IF v_metadata.title IS DISTINCT FROM v_a->>'post_title'
       OR v_metadata.source_url IS DISTINCT FROM v_a->>'url'
       OR v_metadata.category_ids IS DISTINCT FROM v_a->'category_ids'
       OR v_metadata.tag_ids IS DISTINCT FROM v_a->'tag_ids'
       OR v_metadata.wp_modified_at IS DISTINCT FROM v_modified
       OR v_metadata.wp_published_at IS DISTINCT FROM v_post_date
       OR v_metadata.fetched_post_type IS DISTINCT FROM 'post'
       OR v_metadata.fetched_status IS DISTINCT FROM 'publish'
       OR v_work.raw_body IS DISTINCT FROM v_a->>'post_content'
    THEN
        -- A changed WP post may ONLY be sent through safe PH-1 re-fetch.
        -- Never rewrite/reuse this open generation on a mismatch.
        RAISE EXCEPTION 'ARBW_RESUME_SNAPSHOT_CHANGED';
    END IF;
    IF EXISTS (
       SELECT 1 FROM arbw.chunk AS c WHERE c.generation_id=v_generation
    ) THEN
        RAISE EXCEPTION 'ARBW_RESUME_PHASE_MISMATCH';
    END IF;

    -- Data TX-03: ST-04 -> ST-05 -> ST-02, with retained PH-2.
    IF v_state='ST-04' THEN
        UPDATE arbw.article_state AS s SET state_code='ST-05',
            state_updated_at=clock_timestamp(),version=s.version+1
        WHERE s.article_id=v_article_id AND s.state_code='ST-04';
        IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RESUME_STATE_CHANGED'; END IF;
    END IF;
    IF v_state IN ('ST-04','ST-05') THEN
        UPDATE arbw.article_state AS s SET
            state_code='ST-02',phase_code='PH-2',failed_phase_code=NULL,
            last_error_id=NULL,last_execution_id=p_execution,
            state_updated_at=clock_timestamp(),version=s.version+1
        WHERE s.article_id=v_article_id AND s.state_code='ST-05';
        IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RESUME_STATE_CHANGED'; END IF;
    END IF;

    article_id:=v_article_id::text;
    owner_token:=v_token::text;
    generation_id:=v_generation::text;
    phase_code:='PH-2';
    outcome_code:='READY';
    RETURN NEXT;
END;
$arbw_resume$;

-- TX-05 storage accepts externally normalized text and chunk geometry;
-- it does not invent an unapproved CHUNK_SIZE or CHUNK_OVERLAP setting.
-- It must not be reached until the normalizer and CFG gates exist.
CREATE OR REPLACE FUNCTION arbw.commit_tx05_chunks(
    p_execution uuid,p_article_id bigint,p_token uuid,
    p_generation_id bigint,p_normalized text,p_chunks jsonb
) RETURNS TABLE(generation_id text, phase_code text, chunk_count integer)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_tx05$
DECLARE
    v_total bigint;
    v_count integer;
    v_i integer;
    v_index integer;
    v_start bigint;
    v_end bigint;
    v_prev_end bigint:=0;
    v_part text;
    v_item jsonb;
BEGIN
    PERFORM 1 FROM arbw.sync_run r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX05_INACTIVE_RUN'; END IF;
    PERFORM 1 FROM arbw.article_lock AS l
    WHERE l.article_id=p_article_id
      AND l.owner_execution_id=p_execution AND l.owner_token=p_token
    FOR UPDATE OF l;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX05_NOT_OWNER'; END IF;

    PERFORM 1 FROM arbw.article_state AS s
    WHERE s.article_id=p_article_id AND s.state_code='ST-02'
      AND s.phase_code='PH-2' AND s.last_execution_id=p_execution
    FOR UPDATE OF s;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX05_NOT_PH2'; END IF;
    PERFORM 1 FROM arbw.generation AS g
    JOIN arbw.generation_work AS w ON w.generation_id=g.generation_id
    JOIN arbw.generation_metadata AS m ON m.generation_id=g.generation_id
    WHERE g.generation_id=p_generation_id AND g.article_id=p_article_id
      AND g.published_at IS NULL
      AND w.content_sha256=encode(sha256(convert_to(w.raw_body,'UTF8')),'hex')
    FOR UPDATE OF g;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX05_WORK_INVALID'; END IF;

    IF p_normalized IS NULL OR p_normalized=''
       OR jsonb_typeof(p_chunks) IS DISTINCT FROM 'array'
       OR jsonb_array_length(
           CASE WHEN jsonb_typeof(p_chunks)='array'
                THEN p_chunks ELSE '[]'::jsonb END
       )=0
       OR EXISTS (
         SELECT 1 FROM arbw.chunk c WHERE c.generation_id=p_generation_id
       )
    THEN RAISE EXCEPTION 'ARBW_TX05_CHUNK_INVALID'; END IF;

    v_total:=char_length(p_normalized);
    v_count:=jsonb_array_length(p_chunks);
    FOR v_i IN 0..v_count-1 LOOP
        v_item:=p_chunks->v_i;
        IF jsonb_typeof(v_item) IS DISTINCT FROM 'object'
           OR (SELECT count(*) FROM jsonb_object_keys(
                CASE WHEN jsonb_typeof(v_item)='object'
                     THEN v_item ELSE '{}'::jsonb END
              ))<>4
           OR NOT COALESCE(v_item ?& ARRAY[
                'chunk_index','start_offset','end_offset','chunk_text'
              ],FALSE)
           OR jsonb_typeof(v_item->'chunk_index') IS DISTINCT FROM 'number'
           OR jsonb_typeof(v_item->'start_offset') IS DISTINCT FROM 'number'
           OR jsonb_typeof(v_item->'end_offset') IS DISTINCT FROM 'number'
           OR jsonb_typeof(v_item->'chunk_text') IS DISTINCT FROM 'string'
           OR (v_item->>'chunk_index') !~ '^(0|[1-9][0-9]*)$'
           OR (v_item->>'start_offset') !~ '^(0|[1-9][0-9]*)$'
           OR (v_item->>'end_offset') !~ '^[1-9][0-9]*$'
        THEN RAISE EXCEPTION 'ARBW_TX05_CHUNK_INVALID'; END IF;
        v_index:=(v_item->>'chunk_index')::integer;
        v_start:=(v_item->>'start_offset')::bigint;
        v_end:=(v_item->>'end_offset')::bigint;
        v_part:=v_item->>'chunk_text';
        -- Dense zero-based order, valid text slices, no gaps, strict forward
        -- progress and final full coverage. Overlap is allowed but its size
        -- is an unapproved external CFG value, NEVER assumed here.
        IF v_index<>v_i OR v_start<0 OR v_end<=v_start
           OR v_start>=v_total OR v_end>v_total
           OR (v_i=0 AND v_start<>0)
           OR (v_i>0 AND (v_start>v_prev_end OR v_end<=v_prev_end))
           OR v_part IS DISTINCT FROM substring(
               p_normalized FROM (v_start+1)::integer FOR (v_end-v_start)::integer
           )
        THEN RAISE EXCEPTION 'ARBW_TX05_CHUNK_INVALID'; END IF;
        INSERT INTO arbw.chunk (
            generation_id,chunk_index,start_offset,end_offset,
            chunk_text,chunk_sha256
        ) VALUES (
            p_generation_id,v_index,v_start,v_end,v_part,
            encode(sha256(convert_to(v_part,'UTF8')),'hex')
        );
        v_prev_end:=v_end;
    END LOOP;
    IF v_prev_end<>v_total THEN
        RAISE EXCEPTION 'ARBW_TX05_INCOMPLETE_CHUNKS';
    END IF;

    UPDATE arbw.generation AS g SET
       normalized_char_count=v_total,
       normalized_sha256=encode(sha256(convert_to(p_normalized,'UTF8')),'hex'),
       expected_chunk_count=v_count
    WHERE g.generation_id=p_generation_id
      AND g.article_id=p_article_id AND g.published_at IS NULL;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX05_WORK_INVALID'; END IF;
    UPDATE arbw.article_state AS s SET phase_code='PH-3',
        state_updated_at=clock_timestamp(),version=s.version+1
    WHERE s.article_id=p_article_id AND s.state_code='ST-02'
      AND s.phase_code='PH-2' AND s.last_execution_id=p_execution;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX05_STATE_CHANGED'; END IF;

    generation_id:=p_generation_id::text;
    phase_code:='PH-3';
    chunk_count:=v_count;
    RETURN NEXT;
END;
$arbw_tx05$;

-- On post-recheck or post-chunk processing failures, end the owner lease and
-- persist Data TR-08 failed PH. This is not stale lock takeover.
CREATE OR REPLACE FUNCTION arbw.fail_owned_work_article(
    p_execution uuid,p_article_id bigint,p_token uuid,p_error_id text
) RETURNS TABLE(article_id text, phase_code text, outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_fail_article$
DECLARE
    v_phase text;
BEGIN
    IF p_error_id IS NULL OR p_error_id !~ '^ERR-[0-9]{2}$' THEN
        RAISE EXCEPTION 'ARBW_WORK_SAFE_ERROR_ID_REQUIRED';
    END IF;
    PERFORM 1 FROM arbw.sync_run AS r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_WORK_INACTIVE_RUN'; END IF;
    PERFORM 1 FROM arbw.article_lock AS l
    WHERE l.article_id=p_article_id
      AND l.owner_execution_id=p_execution AND l.owner_token=p_token
    FOR UPDATE OF l;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_WORK_NOT_OWNER'; END IF;

    SELECT s.phase_code INTO v_phase FROM arbw.article_state AS s
    WHERE s.article_id=p_article_id AND s.state_code='ST-02'
      AND s.phase_code IN ('PH-1','PH-2','PH-3','PH-4')
      AND s.last_execution_id=p_execution FOR UPDATE OF s;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_WORK_NOT_IN_PROGRESS'; END IF;

    UPDATE arbw.article_state AS s SET
        state_code='ST-04',failed_phase_code=v_phase,
        last_error_id=p_error_id,state_updated_at=clock_timestamp(),
        version=s.version+1
    WHERE s.article_id=p_article_id AND s.state_code='ST-02'
      AND s.last_execution_id=p_execution;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_WORK_STATE_CHANGED'; END IF;
    DELETE FROM arbw.article_lock AS l
    WHERE l.article_id=p_article_id AND l.owner_execution_id=p_execution
      AND l.owner_token=p_token;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_WORK_UNLOCK_FAILED'; END IF;

    article_id:=p_article_id::text;
    phase_code:=v_phase;
    outcome_code:='FAILED';
    RETURN NEXT;
END;
$arbw_fail_article$;

REVOKE ALL ON FUNCTION arbw.resume_if02_generation(uuid,bigint,jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION arbw.commit_tx05_chunks(uuid,bigint,uuid,bigint,text,jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION arbw.fail_owned_work_article(uuid,bigint,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.resume_if02_generation(uuid,bigint,jsonb) TO db_sync;
GRANT EXECUTE ON FUNCTION arbw.commit_tx05_chunks(uuid,bigint,uuid,bigint,text,jsonb) TO db_sync;
GRANT EXECUTE ON FUNCTION arbw.fail_owned_work_article(uuid,bigint,uuid,text) TO db_sync;
