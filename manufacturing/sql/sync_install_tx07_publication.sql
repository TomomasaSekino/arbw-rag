-- TX-07 publication is a single owner-scoped PostgreSQL transaction.
-- A newly and independently read strict IF-02 snapshot must match the raw
-- body and all metadata exactly. No inference from the old TX-04 snapshot.
-- The function NEVER writes to WordPress; it only exposes approved vectors.
CREATE OR REPLACE FUNCTION arbw.publish_tx07_verified(
    p_execution uuid,p_article_id bigint,p_token uuid,
    p_generation_id bigint,p_fresh_snapshot jsonb
) RETURNS TABLE(article_id text,generation_id text,outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_tx07$
DECLARE
    v_wp_id bigint;
    v_meta arbw.generation_metadata%ROWTYPE;
    v_work arbw.generation_work%ROWTYPE;
    v_data jsonb;
    v_expected integer;
    v_chunk_count integer;
    v_embedding_count integer;
    v_condition_count integer;
    v_condition bigint;
    v_modified timestamptz;
    v_date timestamptz;
BEGIN
    PERFORM 1 FROM arbw.sync_run r WHERE r.execution_id=p_execution
      AND r.result_code='RUNNING' AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_INACTIVE_RUN'; END IF;

    SELECT a.wp_post_id INTO v_wp_id FROM arbw.article a
    JOIN arbw.article_lock l USING(article_id)
    WHERE a.article_id=p_article_id AND l.owner_execution_id=p_execution
      AND l.owner_token=p_token FOR UPDATE OF a,l;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_NOT_OWNER'; END IF;

    PERFORM 1 FROM arbw.article_state s
    WHERE s.article_id=p_article_id AND s.state_code='ST-02'
      AND s.phase_code='PH-4' AND s.last_execution_id=p_execution
    FOR UPDATE OF s;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_PHASE_INVALID'; END IF;

    SELECT g.expected_chunk_count INTO v_expected FROM arbw.generation g
    WHERE g.generation_id=p_generation_id AND g.article_id=p_article_id
      AND g.published_at IS NULL AND g.normalized_sha256 IS NOT NULL
      AND g.expected_chunk_count>0 FOR UPDATE OF g;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_GENERATION_INVALID'; END IF;

    SELECT * INTO v_meta FROM arbw.generation_metadata m
    WHERE m.generation_id=p_generation_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_METADATA_MISSING'; END IF;
    SELECT * INTO v_work FROM arbw.generation_work w
    WHERE w.generation_id=p_generation_id FOR UPDATE;
    IF NOT FOUND OR v_work.content_sha256 IS DISTINCT FROM
      encode(sha256(convert_to(v_work.raw_body,'UTF8')),'hex')
    THEN RAISE EXCEPTION 'ARBW_TX07_RAW_INTEGRITY_INVALID'; END IF;

    -- Refuse partially indexed or stale model vectors. Do not default a
    -- condition when several models are present.
    SELECT count(DISTINCT e.condition_id)::integer,MIN(e.condition_id),
           count(*)::integer
    INTO v_condition_count,v_condition,v_embedding_count
    FROM arbw.chunk_embedding e JOIN arbw.chunk c USING(chunk_id)
    WHERE c.generation_id=p_generation_id;
    SELECT count(*)::integer INTO v_chunk_count FROM arbw.chunk c
    WHERE c.generation_id=p_generation_id;
    IF v_chunk_count IS DISTINCT FROM v_expected
       OR v_embedding_count IS DISTINCT FROM v_expected
       OR v_condition_count IS DISTINCT FROM 1
       OR NOT EXISTS(
         SELECT 1 FROM arbw.embedding_condition ec
         WHERE ec.condition_id=v_condition AND ec.lifecycle_state='ACTIVE'
       )
    THEN RAISE EXCEPTION 'ARBW_TX07_EMBEDDINGS_INCOMPLETE'; END IF;

    -- This is the SECOND WordPress read, obtained after embedding.
    IF jsonb_typeof(p_fresh_snapshot) IS DISTINCT FROM 'object'
       OR (SELECT count(*) FROM jsonb_object_keys(
           CASE WHEN jsonb_typeof(p_fresh_snapshot)='object'
                THEN p_fresh_snapshot ELSE '{}'::jsonb END
          ))<>4
       OR NOT COALESCE(p_fresh_snapshot ?& ARRAY[
           'request_id','wp_post_id','recheck_status','article'
          ],false)
       OR p_fresh_snapshot->>'request_id' IS DISTINCT FROM p_execution::text
       OR p_fresh_snapshot->>'wp_post_id' IS DISTINCT FROM v_wp_id::text
       OR p_fresh_snapshot->>'recheck_status' IS DISTINCT FROM 'in_scope'
       OR jsonb_typeof(p_fresh_snapshot->'article') IS DISTINCT FROM 'object'
    THEN RAISE EXCEPTION 'ARBW_TX07_FRESH_SNAPSHOT_REQUIRED'; END IF;
    v_data:=p_fresh_snapshot->'article';
    IF (SELECT count(*) FROM jsonb_object_keys(v_data))<>7
       OR NOT COALESCE(v_data ?& ARRAY[
          'post_title','post_content','url','post_modified_gmt',
          'post_date_gmt','category_ids','tag_ids'],false)
       OR jsonb_typeof(v_data->'post_title') IS DISTINCT FROM 'string'
       OR jsonb_typeof(v_data->'post_content') IS DISTINCT FROM 'string'
       OR jsonb_typeof(v_data->'url') IS DISTINCT FROM 'string'
       OR jsonb_typeof(v_data->'post_modified_gmt') IS DISTINCT FROM 'string'
       OR jsonb_typeof(v_data->'category_ids') IS DISTINCT FROM 'array'
       OR jsonb_typeof(v_data->'tag_ids') IS DISTINCT FROM 'array'
       OR jsonb_typeof(v_data->'post_date_gmt') NOT IN ('string','null')
    THEN RAISE EXCEPTION 'ARBW_TX07_FRESH_SNAPSHOT_INVALID'; END IF;
    v_modified:=(v_data->>'post_modified_gmt')::timestamp AT TIME ZONE 'UTC';
    v_date:=CASE WHEN jsonb_typeof(v_data->'post_date_gmt')='string'
      THEN (v_data->>'post_date_gmt')::timestamp AT TIME ZONE 'UTC'
      ELSE NULL END;

    IF v_meta.title IS DISTINCT FROM v_data->>'post_title'
       OR v_meta.source_url IS DISTINCT FROM v_data->>'url'
       OR v_meta.category_ids IS DISTINCT FROM v_data->'category_ids'
       OR v_meta.tag_ids IS DISTINCT FROM v_data->'tag_ids'
       OR v_meta.wp_modified_at IS DISTINCT FROM v_modified
       OR v_meta.wp_published_at IS DISTINCT FROM v_date
       OR v_meta.fetched_post_type IS DISTINCT FROM 'post'
       OR v_meta.fetched_status IS DISTINCT FROM 'publish'
       OR v_work.raw_body IS DISTINCT FROM v_data->>'post_content'
       OR v_work.source_snapshot->>'wp_post_id' IS DISTINCT FROM v_wp_id::text
       OR v_work.source_snapshot->>'post_modified_gmt' IS DISTINCT FROM
            v_data->>'post_modified_gmt'
    THEN RAISE EXCEPTION 'ARBW_TX07_WORDPRESS_CHANGED'; END IF;

    UPDATE arbw.generation g SET published_at=clock_timestamp()
    WHERE g.generation_id=p_generation_id AND g.article_id=p_article_id
      AND g.published_at IS NULL;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_GENERATION_CHANGED'; END IF;

    UPDATE arbw.article a SET current_generation_id=p_generation_id,
      baseline_exists=true,baseline_post_type='post',
      baseline_status='publish',baseline_modified_at=v_modified,
      last_synced_at=clock_timestamp(),updated_at=clock_timestamp()
    WHERE a.article_id=p_article_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_ARTICLE_CHANGED'; END IF;

    UPDATE arbw.generation_metadata m SET synced_at=clock_timestamp()
    WHERE m.generation_id=p_generation_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_METADATA_CHANGED'; END IF;

    UPDATE arbw.article_state s SET state_code='ST-03',phase_code=NULL,
      publication_code='PUB-02',failed_phase_code=NULL,last_error_id=NULL,
      state_updated_at=clock_timestamp(),version=s.version+1
    WHERE s.article_id=p_article_id AND s.state_code='ST-02'
      AND s.phase_code='PH-4' AND s.last_execution_id=p_execution;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_STATE_CHANGED'; END IF;

    -- Clear obsolete exclusion only as part of the verified publication.
    DELETE FROM arbw.search_suppression s WHERE s.article_id=p_article_id;
    DELETE FROM arbw.article_lock l
    WHERE l.article_id=p_article_id AND l.owner_execution_id=p_execution
      AND l.owner_token=p_token;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX07_UNLOCK_FAILED'; END IF;

    INSERT INTO arbw.event_log (
      execution_id,article_id,component_code,function_id,event_code,
      result_code,stage,safe_detail
    ) VALUES (
      p_execution,p_article_id,'CMP-06','TX-07','generation_published',
      'SUCCESS','TX-07','{}'::jsonb
    );
    article_id:=p_article_id::text;
    generation_id:=p_generation_id::text;
    outcome_code:='UPDATED';
    RETURN NEXT;
END;
$arbw_tx07$;

REVOKE ALL ON FUNCTION arbw.publish_tx07_verified(
  uuid,bigint,uuid,bigint,jsonb
) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.publish_tx07_verified(
  uuid,bigint,uuid,bigint,jsonb
) TO db_sync;
