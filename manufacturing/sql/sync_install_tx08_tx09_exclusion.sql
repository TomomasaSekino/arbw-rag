-- TX-08/09: suppress an EXISTING, positively identified out-of-scope WP post.
-- A failed WP-CLI read is NEVER proof of complete_deleted.
-- TX-08 keeps the token until TX-09 finalization; two atomic DB statements.
CREATE OR REPLACE FUNCTION arbw.tx08_suppress_out_of_scope(
    p_execution uuid,p_article_id bigint,p_token uuid,p_snapshot jsonb
) RETURNS TABLE(article_id text,outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER AS $arbw_tx08$
DECLARE
  v_wp bigint;
  v_kind text;
  v_status text;
  v_modified timestamptz;
  v_digest text;
BEGIN
  PERFORM 1 FROM arbw.sync_run r WHERE r.execution_id=p_execution
    AND r.result_code='RUNNING' AND r.ended_at IS NULL FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX08_RUN_NOT_ACTIVE'; END IF;

  SELECT a.wp_post_id INTO v_wp FROM arbw.article a
  JOIN arbw.article_lock l USING(article_id)
  WHERE a.article_id=p_article_id AND l.owner_execution_id=p_execution
    AND l.owner_token=p_token FOR UPDATE OF a,l;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX08_NOT_OWNER'; END IF;

  PERFORM 1 FROM arbw.article_state s WHERE s.article_id=p_article_id
    AND s.state_code IN ('ST-01','ST-03','ST-04','ST-05','ST-06')
  FOR UPDATE OF s;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX08_STATE_NOT_ELIGIBLE'; END IF;

  IF jsonb_typeof(p_snapshot) IS DISTINCT FROM 'object' OR
     (SELECT count(*) FROM jsonb_object_keys(CASE
       WHEN jsonb_typeof(p_snapshot)='object' THEN p_snapshot
       ELSE '{}'::jsonb END))<>6 OR
     NOT COALESCE(p_snapshot ?& ARRAY[
       'request_id','wp_post_id','recheck_status','post_type',
       'post_status','post_modified_gmt'],false) OR
     p_snapshot->>'request_id' IS DISTINCT FROM p_execution::text OR
     p_snapshot->>'wp_post_id' IS DISTINCT FROM v_wp::text OR
     p_snapshot->>'recheck_status' IS DISTINCT FROM 'out_of_scope' OR
     jsonb_typeof(p_snapshot->'post_type') IS DISTINCT FROM 'string' OR
     jsonb_typeof(p_snapshot->'post_status') IS DISTINCT FROM 'string' OR
     jsonb_typeof(p_snapshot->'post_modified_gmt') IS DISTINCT FROM 'string'
  THEN RAISE EXCEPTION 'ARBW_TX08_STRICT_WP_RECHECK_REQUIRED'; END IF;
  v_kind:=p_snapshot->>'post_type';
  v_status:=p_snapshot->>'post_status';
  IF v_kind='post' AND v_status='publish' THEN
    RAISE EXCEPTION 'ARBW_TX08_IN_SCOPE_FORBIDDEN'; END IF;
  v_modified:=(p_snapshot->>'post_modified_gmt')::timestamp AT TIME ZONE 'UTC';
  v_digest:=encode(sha256(convert_to(p_snapshot::text,'UTF8')),'hex');

  INSERT INTO arbw.search_suppression AS s(
    article_id,reason_code,suppressed_at,execution_id
  ) VALUES(p_article_id,'existing_out_of_scope',clock_timestamp(),p_execution)
  ON CONFLICT ON CONSTRAINT search_suppression_pkey DO UPDATE
    SET reason_code='existing_out_of_scope',
        suppressed_at=clock_timestamp(),execution_id=p_execution;

  INSERT INTO arbw.event_log(
    execution_id,article_id,component_code,function_id,event_code,
    result_code,stage,safe_detail
  ) VALUES(
    p_execution,p_article_id,'CMP-06','TX-08','exclusion_suppressed',
    'SUCCESS','TX-08',jsonb_build_object('snapshot_sha256',v_digest)
  );
  article_id:=p_article_id::text;
  outcome_code:='SUPPRESSED';
  RETURN NEXT;
END;
$arbw_tx08$;

CREATE OR REPLACE FUNCTION arbw.tx09_finalize_out_of_scope(
    p_execution uuid,p_article_id bigint,p_token uuid,p_snapshot jsonb
) RETURNS TABLE(article_id text,outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER AS $arbw_tx09$
DECLARE
  v_wp bigint;
  v_digest text;
  v_modified timestamptz;
  v_kind text;
  v_status text;
BEGIN
  PERFORM 1 FROM arbw.sync_run r WHERE r.execution_id=p_execution
    AND r.result_code='RUNNING' AND r.ended_at IS NULL FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_RUN_NOT_ACTIVE'; END IF;
  SELECT a.wp_post_id INTO v_wp FROM arbw.article a
  JOIN arbw.article_lock l USING(article_id)
  WHERE a.article_id=p_article_id AND l.owner_execution_id=p_execution
    AND l.owner_token=p_token FOR UPDATE OF a,l;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_NOT_OWNER'; END IF;
  PERFORM 1 FROM arbw.article_state s WHERE s.article_id=p_article_id
    AND s.state_code IN ('ST-01','ST-03','ST-04','ST-05','ST-06')
  FOR UPDATE OF s;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_STATE_NOT_ELIGIBLE'; END IF;
  PERFORM 1 FROM arbw.search_suppression s
  WHERE s.article_id=p_article_id AND s.reason_code='existing_out_of_scope'
    AND s.execution_id=p_execution FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_SUPPRESSION_MISSING'; END IF;

  IF jsonb_typeof(p_snapshot) IS DISTINCT FROM 'object'
     OR p_snapshot->>'request_id' IS DISTINCT FROM p_execution::text
     OR p_snapshot->>'wp_post_id' IS DISTINCT FROM v_wp::text
     OR p_snapshot->>'recheck_status' IS DISTINCT FROM 'out_of_scope'
     OR jsonb_typeof(p_snapshot->'post_type') IS DISTINCT FROM 'string'
     OR jsonb_typeof(p_snapshot->'post_status') IS DISTINCT FROM 'string'
     OR jsonb_typeof(p_snapshot->'post_modified_gmt') IS DISTINCT FROM 'string'
     OR (SELECT count(*) FROM jsonb_object_keys(CASE
        WHEN jsonb_typeof(p_snapshot)='object' THEN p_snapshot
        ELSE '{}'::jsonb END))<>6
  THEN RAISE EXCEPTION 'ARBW_TX09_SNAPSHOT_INVALID'; END IF;
  v_kind:=p_snapshot->>'post_type';
  v_status:=p_snapshot->>'post_status';
  IF v_kind='post' AND v_status='publish' THEN
    RAISE EXCEPTION 'ARBW_TX09_IN_SCOPE_FORBIDDEN'; END IF;
  v_modified:=(p_snapshot->>'post_modified_gmt')::timestamp AT TIME ZONE 'UTC';
  v_digest:=encode(sha256(convert_to(p_snapshot::text,'UTF8')),'hex');
  -- Only the MOST RECENT evidence for the current article/run may
  -- finalize suppression. Matching an older event after a later TX-08
  -- would silently finalize against stale WordPress status.
  PERFORM 1 FROM arbw.event_log e WHERE e.execution_id=p_execution
    AND e.article_id=p_article_id AND e.event_code='exclusion_suppressed'
    AND e.stage='TX-08' AND e.event_id=(
      SELECT MAX(latest.event_id) FROM arbw.event_log latest
      WHERE latest.execution_id=p_execution AND latest.article_id=p_article_id
        AND latest.event_code='exclusion_suppressed'
        AND latest.stage='TX-08'
    )
    AND e.safe_detail->>'snapshot_sha256'=v_digest;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_EVIDENCE_MISMATCH'; END IF;

  UPDATE arbw.article a SET baseline_exists=true,
    baseline_post_type=v_kind,baseline_status=v_status,
    baseline_modified_at=v_modified,last_synced_at=clock_timestamp(),
    updated_at=clock_timestamp()
  WHERE a.article_id=p_article_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_ARTICLE_CHANGED'; END IF;
  UPDATE arbw.article_state s SET state_code='ST-06',
    phase_code=NULL,publication_code='PUB-03',
    failed_phase_code=NULL,last_error_id=NULL,
    state_updated_at=clock_timestamp(),version=s.version+1
  WHERE s.article_id=p_article_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_STATE_CHANGED'; END IF;
  DELETE FROM arbw.article_lock l WHERE l.article_id=p_article_id
    AND l.owner_execution_id=p_execution AND l.owner_token=p_token;
  IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX09_UNLOCK_FAILED'; END IF;
  INSERT INTO arbw.event_log(
    execution_id,article_id,component_code,function_id,event_code,
    result_code,stage,safe_detail
  ) VALUES(
    p_execution,p_article_id,'CMP-06','TX-09','exclusion_finalized',
    'SUCCESS','TX-09','{}'::jsonb
  );
  article_id:=p_article_id::text;
  outcome_code:='EXCLUDED';
  RETURN NEXT;
END;
$arbw_tx09$;

REVOKE ALL ON FUNCTION arbw.tx08_suppress_out_of_scope(uuid,bigint,uuid,jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION arbw.tx09_finalize_out_of_scope(uuid,bigint,uuid,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.tx08_suppress_out_of_scope(uuid,bigint,uuid,jsonb) TO db_sync;
GRANT EXECUTE ON FUNCTION arbw.tx09_finalize_out_of_scope(uuid,bigint,uuid,jsonb) TO db_sync;
