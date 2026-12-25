-- TX-06 atomic embedding attachment. No model/provider/dimension is defaulted.
-- Only an explicitly ACTIVE embedding_condition and the owner lease may commit.
-- PH-4 is still unpublished; publication is a separate guarded transaction.
CREATE OR REPLACE FUNCTION arbw.commit_tx06_embeddings(
    p_execution uuid,p_article_id bigint,p_token uuid,p_generation_id bigint,
    p_condition_id bigint,p_provider text,p_model text,p_revision text,
    p_vectors jsonb
) RETURNS TABLE(generation_id text,phase_code text,embedding_count integer)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_tx06$
DECLARE
    v_expected integer;
    v_count integer;
    v_dimension integer;
    v_provider text;
    v_model text;
    v_revision text;
    v_row jsonb;
    v_value jsonb;
    v_vector public.vector;
    v_chunk_id bigint;
    v_index integer;
    v_i integer;
    v_numeric_count integer;
    v_nonzero boolean;
BEGIN
    IF p_article_id IS NULL OR p_article_id<=0
       OR p_generation_id IS NULL OR p_generation_id<=0
       OR p_condition_id IS NULL OR p_condition_id<=0
       OR p_provider IS NULL OR p_model IS NULL OR p_revision IS NULL
    THEN RAISE EXCEPTION 'ARBW_TX06_CONTEXT_INVALID'; END IF;

    PERFORM 1 FROM arbw.sync_run r WHERE r.execution_id=p_execution
       AND r.result_code='RUNNING' AND r.ended_at IS NULL FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX06_INACTIVE_RUN'; END IF;

    PERFORM 1 FROM arbw.article_lock l WHERE l.article_id=p_article_id
       AND l.owner_execution_id=p_execution AND l.owner_token=p_token
       FOR UPDATE OF l;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX06_NOT_OWNER'; END IF;

    PERFORM 1 FROM arbw.article_state s WHERE s.article_id=p_article_id
       AND s.state_code='ST-02' AND s.phase_code='PH-3'
       AND s.last_execution_id=p_execution FOR UPDATE OF s;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX06_PHASE_INVALID'; END IF;

    SELECT g.expected_chunk_count INTO v_expected
    FROM arbw.generation g WHERE g.generation_id=p_generation_id
      AND g.article_id=p_article_id AND g.published_at IS NULL
      AND g.normalized_sha256 IS NOT NULL
    FOR UPDATE OF g;
    IF NOT FOUND OR v_expected IS NULL OR v_expected<=0
    THEN RAISE EXCEPTION 'ARBW_TX06_GENERATION_INVALID'; END IF;

    SELECT ec.dimensions,ec.provider_code,ec.model_id,ec.model_revision
    INTO v_dimension,v_provider,v_model,v_revision
    FROM arbw.embedding_condition ec WHERE ec.condition_id=p_condition_id
      AND ec.lifecycle_state='ACTIVE' FOR SHARE OF ec;
    IF NOT FOUND OR v_dimension IS NULL OR v_dimension<=0
       OR p_provider IS DISTINCT FROM v_provider
       OR p_model IS DISTINCT FROM v_model
       OR p_revision IS DISTINCT FROM v_revision
    THEN RAISE EXCEPTION 'ARBW_TX06_CONDITION_MISMATCH'; END IF;

    SELECT count(*)::integer INTO v_count FROM arbw.chunk c
    WHERE c.generation_id=p_generation_id;
    IF v_count IS DISTINCT FROM v_expected
       OR EXISTS(SELECT 1 FROM arbw.chunk_embedding e
                 JOIN arbw.chunk c ON e.chunk_id=c.chunk_id
                 WHERE c.generation_id=p_generation_id)
    THEN RAISE EXCEPTION 'ARBW_TX06_CHUNKS_INVALID'; END IF;

    IF jsonb_typeof(p_vectors) IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_vectors)<>v_expected
    THEN RAISE EXCEPTION 'ARBW_TX06_VECTOR_SET_INVALID'; END IF;

    FOR v_i IN 0..v_expected-1 LOOP
        v_row:=p_vectors->v_i;
        IF jsonb_typeof(v_row) IS DISTINCT FROM 'object'
           OR (SELECT count(*) FROM jsonb_object_keys(v_row))<>2
           OR NOT (v_row ?& ARRAY['chunk_index','embedding'])
           OR jsonb_typeof(v_row->'chunk_index') IS DISTINCT FROM 'number'
           OR (v_row->>'chunk_index') IS DISTINCT FROM v_i::text
           OR jsonb_typeof(v_row->'embedding') IS DISTINCT FROM 'array'
           OR jsonb_array_length(v_row->'embedding')<>v_dimension
        THEN RAISE EXCEPTION 'ARBW_TX06_VECTOR_GEOMETRY_INVALID'; END IF;

        v_value:=v_row->'embedding';
        SELECT count(*)::integer,
               COALESCE(bool_or((e.value::text)::numeric<>0),false)
        INTO v_numeric_count,v_nonzero
        FROM jsonb_array_elements(v_value) e
        WHERE jsonb_typeof(e.value)='number';
        IF v_numeric_count<>v_dimension OR NOT v_nonzero THEN
            RAISE EXCEPTION 'ARBW_TX06_VECTOR_ELEMENTS_INVALID';
        END IF;
        -- vector's PostgreSQL input parser and defined column dimension
        -- reject non-finite or out-of-range values transactionally.
        v_vector:=(v_value::text)::public.vector;
        IF public.vector_dims(v_vector)<>v_dimension THEN
            RAISE EXCEPTION 'ARBW_TX06_VECTOR_DIMENSION_INVALID';
        END IF;

        SELECT c.chunk_id INTO v_chunk_id FROM arbw.chunk c
        WHERE c.generation_id=p_generation_id AND c.chunk_index=v_i
        FOR UPDATE OF c;
        IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX06_MISSING_CHUNK'; END IF;
        INSERT INTO arbw.chunk_embedding(chunk_id,condition_id,embedding)
        VALUES(v_chunk_id,p_condition_id,v_vector);
    END LOOP;

    UPDATE arbw.article_state s
    SET phase_code='PH-4',state_updated_at=clock_timestamp(),
        version=s.version+1
    WHERE s.article_id=p_article_id AND s.state_code='ST-02'
      AND s.phase_code='PH-3' AND s.last_execution_id=p_execution;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX06_STATE_CHANGED'; END IF;
    UPDATE arbw.article_lock l SET heartbeat_at=clock_timestamp()
    WHERE l.article_id=p_article_id AND l.owner_execution_id=p_execution
      AND l.owner_token=p_token;
    IF NOT FOUND THEN RAISE EXCEPTION 'ARBW_TX06_LEASE_LOST'; END IF;

    generation_id:=p_generation_id::text;
    phase_code:='PH-4';
    embedding_count:=v_expected;
    RETURN NEXT;
END;
$arbw_tx06$;

REVOKE ALL ON FUNCTION arbw.commit_tx06_embeddings(
    uuid,bigint,uuid,bigint,bigint,text,text,text,jsonb
) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.commit_tx06_embeddings(
    uuid,bigint,uuid,bigint,bigint,text,text,text,jsonb
) TO db_sync;
