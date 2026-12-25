-- Migration 0005 TX-05 hardening; 0004 is immutable historical source.
-- PH-3 heartbeat, forward-only start offsets, approved ERR-01..12 domain.
-- No unapproved chunk size, overlap length or stale-lock recovery policy.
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
    v_prev_start bigint:=-1;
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
    THEN RAISE EXCEPTION 'ARBW_TX05_CHUNK_INVALID'; END IF;

    -- Data SQL-06 retry semantics: rebuild the PH-2 generation's chunks
    -- in the same transaction only if no embeddings depend on them.
    -- A failed validation rolls back the deletion together with inserts.
    -- PH-3, published and another owner's generation are already denied.
    IF EXISTS (
      SELECT 1 FROM arbw.chunk_embedding e
      JOIN arbw.chunk c USING(chunk_id)
      WHERE c.generation_id=p_generation_id
    ) THEN RAISE EXCEPTION 'ARBW_TX05_REBUILD_EMBEDDING_EXISTS'; END IF;
    DELETE FROM arbw.chunk c WHERE c.generation_id=p_generation_id;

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
           OR (v_i>0 AND (v_start<=v_prev_start OR v_start>v_prev_end OR v_end<=v_prev_end))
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
        v_prev_start:=v_start;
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

    -- Data 07: successful DB commit refreshes the owned article heartbeat.
    -- A failed transaction rolls this update back with chunks and PH-3.
    UPDATE arbw.article_lock AS l SET heartbeat_at=clock_timestamp()
    WHERE l.article_id=p_article_id AND l.owner_execution_id=p_execution
      AND l.owner_token=p_token;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX05_HEARTBEAT_OWNER_LOST'; END IF;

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
    IF p_error_id IS NULL OR p_error_id NOT IN (
        'ERR-01','ERR-02','ERR-03','ERR-04','ERR-05','ERR-06',
        'ERR-07','ERR-08','ERR-09','ERR-10','ERR-11','ERR-12'
    ) THEN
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


REVOKE ALL ON FUNCTION arbw.commit_tx05_chunks(uuid,bigint,uuid,bigint,text,jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION arbw.fail_owned_work_article(uuid,bigint,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.commit_tx05_chunks(uuid,bigint,uuid,bigint,text,jsonb) TO db_sync;
GRANT EXECUTE ON FUNCTION arbw.fail_owned_work_article(uuid,bigint,uuid,text) TO db_sync;


-- TX-03 safe PH-1 refetch when the retained PH-2 snapshot changed.
-- An exact match reuses the existing open generation. Only a precise
-- ARBW_RESUME_SNAPSHOT_CHANGED may replace the old unpublished work.
-- Both delete/re-stage and fresh TX-03 claim happen in one transaction.
CREATE OR REPLACE FUNCTION arbw.reconcile_if02_generation(
    p_execution uuid,p_wp_post_id bigint,p_snapshot jsonb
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
    BEGIN
        RETURN QUERY SELECT * FROM arbw.resume_if02_generation(
            p_execution,p_wp_post_id,p_snapshot
        );
        RETURN;
    EXCEPTION WHEN raise_exception THEN
        GET STACKED DIAGNOSTICS v_error=MESSAGE_TEXT;
        IF v_error <> 'ARBW_RESUME_SNAPSHOT_CHANGED' THEN
            RAISE;
        END IF;
    END;

    -- The failed resume subtransaction rolled back its attempted owner lock.
    -- Repeat eligibility checks under row locks before deleting any work.
    PERFORM 1 FROM arbw.sync_run r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RECONCILE_INACTIVE_RUN'; END IF;

    SELECT a.article_id,s.state_code,s.phase_code,s.failed_phase_code,
           s.last_execution_id
    INTO v_article,v_state,v_phase,v_failed,v_last_run
    FROM arbw.article a JOIN arbw.article_state s USING(article_id)
    WHERE a.wp_post_id=p_wp_post_id FOR UPDATE OF a,s;
    IF NOT FOUND OR v_phase IS DISTINCT FROM 'PH-2' OR
       NOT (
          (v_state='ST-02' AND v_last_run=p_execution)
          OR
          (v_state IN ('ST-04','ST-05') AND v_failed='PH-2'
           AND v_last_run IS NOT NULL AND (
              v_last_run=p_execution OR EXISTS(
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
    IF NOT FOUND OR v_old_generation IS NULL
       OR EXISTS (
         SELECT 1 FROM arbw.article a
         WHERE a.article_id=v_article AND a.current_generation_id=v_old_generation
       )
       OR NOT EXISTS(
         SELECT 1 FROM arbw.generation_metadata m
         WHERE m.generation_id=v_old_generation
       )
       OR NOT EXISTS(
         SELECT 1 FROM arbw.generation_work w
         WHERE w.generation_id=v_old_generation
           AND w.content_sha256=encode(
               sha256(convert_to(w.raw_body,'UTF8')),'hex'
           )
       )
       OR EXISTS (
         SELECT 1 FROM arbw.chunk c WHERE c.generation_id=v_old_generation
       )
       OR EXISTS (
         SELECT 1 FROM arbw.chunk_embedding e JOIN arbw.chunk c
              ON c.chunk_id=e.chunk_id WHERE c.generation_id=v_old_generation
       )
    THEN RAISE EXCEPTION 'ARBW_RECONCILE_UNSAFE_OLD_GENERATION'; END IF;

    -- No prior published generation or search suppression is touched.
    DELETE FROM arbw.generation g
    WHERE g.generation_id=v_old_generation AND g.article_id=v_article
      AND g.published_at IS NULL;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RECONCILE_OLD_DELETE_FAILED'; END IF;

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
        p_execution,p_wp_post_id,p_snapshot
    );
END;
$arbw_reconcile$;

REVOKE ALL ON FUNCTION arbw.reconcile_if02_generation(uuid,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.reconcile_if02_generation(uuid,bigint,jsonb) TO db_sync;


-- Existing n8n IF-02 lease is already owned. In a verified retry phase,
-- allow a changed WP recheck to replace ONLY an unpublished PH-2 generation
-- instead of getting permanently blocked by ARBW_IF02_OPEN_GENERATION.
-- Exact matches retain the original work without silently overwriting it.
-- No other run's ST-02, live owner, PH-3 or published work can be taken.
CREATE OR REPLACE FUNCTION arbw.finish_or_rebuild_if02_article(
    p_execution uuid,p_article_id bigint,p_owner_token uuid,
    p_outcome text,p_snapshot jsonb
) RETURNS TABLE(article_id text,outcome_code text,generation_id text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_restage$
DECLARE
    v_error text;
    v_state text;
    v_phase text;
    v_failed text;
    v_last_run uuid;
    v_old bigint;
    v_meta arbw.generation_metadata%ROWTYPE;
    v_work arbw.generation_work%ROWTYPE;
    v_article jsonb;
    v_same boolean;
BEGIN
    BEGIN
        RETURN QUERY SELECT * FROM arbw.finish_if02_article(
            p_execution,p_article_id,p_owner_token,p_outcome,p_snapshot
        );
        RETURN;
    EXCEPTION WHEN raise_exception THEN
        GET STACKED DIAGNOSTICS v_error=MESSAGE_TEXT;
        IF v_error <> 'ARBW_IF02_OPEN_GENERATION' OR p_outcome<>'in_scope' THEN
            RAISE;
        END IF;
    END;

    -- A rejected staging call never commits its writes; all operations below
    -- still use the original, durable, ownership-checked article lease.
    PERFORM 1 FROM arbw.sync_run r
    WHERE r.execution_id=p_execution AND r.result_code='RUNNING'
      AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RESTAGE_INACTIVE_RUN'; END IF;

    SELECT s.state_code,s.phase_code,s.failed_phase_code,s.last_execution_id
    INTO v_state,v_phase,v_failed,v_last_run
    FROM arbw.article_state s
    WHERE s.article_id=p_article_id FOR UPDATE;
    IF NOT FOUND OR v_phase IS DISTINCT FROM 'PH-2'
       OR NOT (
         (v_state='ST-02' AND v_last_run=p_execution)
         OR (v_state IN ('ST-04','ST-05') AND v_failed='PH-2'
             AND v_last_run IS NOT NULL
             AND (v_last_run=p_execution OR EXISTS(
                SELECT 1 FROM arbw.sync_run r
                WHERE r.execution_id=v_last_run AND r.ended_at IS NOT NULL
                  AND r.result_code<>'RUNNING'
             )))
       )
    THEN RAISE EXCEPTION 'ARBW_RESTAGE_RECOVERY_NOT_APPROVED'; END IF;

    PERFORM 1 FROM arbw.article_lock l
    WHERE l.article_id=p_article_id
      AND l.owner_execution_id=p_execution AND l.owner_token=p_owner_token
    FOR UPDATE OF l;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RESTAGE_NOT_OWNER'; END IF;

    SELECT g.generation_id INTO v_old FROM arbw.generation g
    WHERE g.article_id=p_article_id AND g.published_at IS NULL
    FOR UPDATE OF g;
    IF NOT FOUND OR v_old IS NULL
       OR EXISTS(SELECT 1 FROM arbw.chunk c WHERE c.generation_id=v_old)
       OR EXISTS(SELECT 1 FROM arbw.article a
                 WHERE a.article_id=p_article_id
                   AND a.current_generation_id=v_old)
    THEN RAISE EXCEPTION 'ARBW_RESTAGE_UNSAFE_GENERATION'; END IF;
    SELECT * INTO v_meta FROM arbw.generation_metadata m
    WHERE m.generation_id=v_old;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RESTAGE_METADATA_MISSING'; END IF;
    SELECT * INTO v_work FROM arbw.generation_work w
    WHERE w.generation_id=v_old;
    IF NOT FOUND OR v_work.content_sha256 IS DISTINCT FROM
        encode(sha256(convert_to(v_work.raw_body,'UTF8')),'hex')
    THEN RAISE EXCEPTION 'ARBW_RESTAGE_WORK_CORRUPT'; END IF;

    v_article:=p_snapshot->'article';
    v_same:=p_snapshot->>'wp_post_id' IS NOT DISTINCT FROM
        (SELECT a.wp_post_id::text FROM arbw.article a
         WHERE a.article_id=p_article_id)
       AND v_article->>'post_title' IS NOT DISTINCT FROM v_meta.title
       AND v_article->>'post_content' IS NOT DISTINCT FROM v_work.raw_body
       AND v_article->>'url' IS NOT DISTINCT FROM v_meta.source_url
       AND v_article->'category_ids' IS NOT DISTINCT FROM v_meta.category_ids
       AND v_article->'tag_ids' IS NOT DISTINCT FROM v_meta.tag_ids
       AND v_article->>'post_modified_gmt' IS NOT DISTINCT FROM
           to_char(v_meta.wp_modified_at AT TIME ZONE 'UTC',
                   'YYYY-MM-DD HH24:MI:SS')
       AND v_article->>'post_date_gmt' IS NOT DISTINCT FROM
           CASE WHEN v_meta.wp_published_at IS NULL THEN NULL ELSE
             to_char(v_meta.wp_published_at AT TIME ZONE 'UTC',
                     'YYYY-MM-DD HH24:MI:SS') END;
    -- Existing snapshot exact: no unnecessary delete/re-issue of generation.
    -- The current lease is released; a later approved TX-03 may reclaim.
    IF v_same THEN
        DELETE FROM arbw.article_lock l
        WHERE l.article_id=p_article_id
          AND l.owner_execution_id=p_execution
          AND l.owner_token=p_owner_token;
        IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RESTAGE_UNLOCK_FAILED'; END IF;
        article_id:=p_article_id::text;
        outcome_code:='DEFERRED';
        generation_id:=v_old::text;
        RETURN NEXT;
        RETURN;
    END IF;

    -- The full strict IF-02 contract is revalidated by finish_if02_article
    -- before this transaction may commit. Malformed input rolls EVERYTHING
    -- back, including removal of the old generation and owner release.
    DELETE FROM arbw.generation g WHERE g.generation_id=v_old
      AND g.article_id=p_article_id AND g.published_at IS NULL;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_RESTAGE_DELETE_FAILED'; END IF;
    RETURN QUERY SELECT * FROM arbw.finish_if02_article(
        p_execution,p_article_id,p_owner_token,'in_scope',p_snapshot
    );
END;
$arbw_restage$;

REVOKE ALL ON FUNCTION arbw.finish_or_rebuild_if02_article(uuid,bigint,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.finish_or_rebuild_if02_article(uuid,bigint,uuid,text,jsonb) TO db_sync;
