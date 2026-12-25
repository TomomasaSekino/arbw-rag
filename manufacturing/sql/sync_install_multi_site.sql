-- 0011 multi-site database (old design designation 0015). New empty DB only.
-- No existing row migration, default account, or import_public_article path.
CREATE TABLE arbw.account (
    account_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    site_id text NOT NULL UNIQUE CHECK (length(btrim(site_id)) > 0)
);
GRANT SELECT, INSERT ON arbw.account TO db_sync;
GRANT USAGE, SELECT ON SEQUENCE arbw.account_account_id_seq TO db_sync;

ALTER TABLE arbw.article ADD COLUMN account_id bigint
  REFERENCES arbw.account(account_id);
-- A new empty DB is required: disallow assigning legacy articles to a guessed site.
DO $assert_empty$
BEGIN
  IF EXISTS (SELECT 1 FROM arbw.article) THEN
    RAISE EXCEPTION 'ARBW_MULTI_SITE_REQUIRES_EMPTY_DB';
  END IF;
END $assert_empty$;
ALTER TABLE arbw.article ALTER COLUMN account_id SET NOT NULL;
ALTER TABLE arbw.article DROP CONSTRAINT article_wp_post_id_key;
ALTER TABLE arbw.article ADD CONSTRAINT article_account_wp_post_id_key
   UNIQUE (account_id,wp_post_id);

-- Article site is derived through article_id in associated tables; do not duplicate account_id.

CREATE OR REPLACE FUNCTION arbw.resolve_account_id(p_site_id text)
RETURNS bigint LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_account_resolver$
DECLARE
    v_account_id bigint;
BEGIN
    IF p_site_id IS NULL OR btrim(p_site_id) = '' THEN
       RAISE EXCEPTION 'ARBW_SITE_ID_INVALID';
    END IF;
    INSERT INTO arbw.account AS a(site_id) VALUES(p_site_id)
    ON CONFLICT (site_id) DO NOTHING
    RETURNING a.account_id INTO v_account_id;
    IF v_account_id IS NULL THEN
        SELECT a.account_id INTO v_account_id
        FROM arbw.account AS a WHERE a.site_id=p_site_id;
    END IF;
    RETURN v_account_id;
END;
$arbw_account_resolver$;
REVOKE ALL ON FUNCTION arbw.resolve_account_id(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.resolve_account_id(text) TO db_sync;

-- Old signature explicitly removed rather than maintained as a compatibility API.
DROP FUNCTION arbw.begin_if02_article(uuid,bigint);
CREATE OR REPLACE FUNCTION arbw.begin_if02_article(
    p_execution uuid, p_account_id bigint, p_wp_post_id bigint
) RETURNS TABLE(article_id text, owner_token text, outcome_code text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_if02_begin$
DECLARE
    v_article_id bigint;
    v_token uuid;
BEGIN
    IF p_account_id IS NULL OR NOT EXISTS (SELECT 1 FROM arbw.account WHERE account_id=p_account_id) THEN
        RAISE EXCEPTION 'ARBW_ACCOUNT_UNKNOWN';
    END IF;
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
        INSERT INTO arbw.article AS a(account_id,wp_post_id) VALUES(p_account_id,p_wp_post_id)
        ON CONFLICT ON CONSTRAINT article_account_wp_post_id_key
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


REVOKE ALL ON FUNCTION arbw.begin_if02_article(uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.begin_if02_article(uuid,bigint,bigint) TO db_sync;

-- Replacement functions are installed with new signatures only.
DROP FUNCTION arbw.process_sync_candidate_lifecycle(uuid,bigint,text);
DROP FUNCTION arbw.record_safe_if02_cleanup(uuid,bigint,uuid);
DROP FUNCTION arbw.record_safe_candidate_failure(uuid,bigint,text,text);
DROP FUNCTION arbw.resume_if02_generation(uuid,bigint,jsonb);
DROP FUNCTION arbw.reconcile_if02_generation(uuid,bigint,jsonb);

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

CREATE OR REPLACE FUNCTION arbw.record_safe_if02_cleanup(
    p_execution uuid,p_account_id bigint,p_wp_post_id bigint,p_owner_token uuid
) RETURNS TABLE(article_id text,outcome_code text,event_id text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_safe_if02_cleanup$
BEGIN
    IF p_account_id IS NULL OR NOT EXISTS (
       SELECT 1 FROM arbw.account WHERE account_id=p_account_id
    ) THEN RAISE EXCEPTION 'ARBW_ACCOUNT_UNKNOWN'; END IF;
    IF p_execution IS NULL OR p_wp_post_id IS NULL
       OR p_wp_post_id <= 0 OR p_owner_token IS NULL THEN
        RAISE EXCEPTION 'ARBW_IF02_CLEANUP_OWNER_INVALID';
    END IF;
    PERFORM 1
    FROM arbw.article_lock l
    JOIN arbw.article a ON a.article_id=l.article_id
    WHERE a.account_id=p_account_id AND a.wp_post_id=p_wp_post_id
      AND l.owner_execution_id=p_execution
      AND l.owner_token=p_owner_token
    FOR UPDATE OF l;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ARBW_IF02_CLEANUP_OWNER_INVALID';
    END IF;
    RETURN QUERY SELECT f.article_id,f.outcome_code,f.event_id
    FROM arbw.record_safe_candidate_failure(
        p_execution,p_account_id,p_wp_post_id,'IF-02','ERR-03'
    ) AS f;
END;
$arbw_safe_if02_cleanup$;

REVOKE ALL ON FUNCTION arbw.record_safe_if02_cleanup(uuid,bigint,bigint,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.record_safe_if02_cleanup(uuid,bigint,bigint,uuid) TO db_sync;

CREATE OR REPLACE FUNCTION arbw.record_safe_candidate_failure(
    p_execution uuid,p_account_id bigint,p_wp_post_id bigint,p_stage text,p_error_id text
) RETURNS TABLE(article_id text,outcome_code text,event_id text)
LANGUAGE plpgsql SECURITY INVOKER
AS $arbw_safe_failure$
DECLARE
    v_article bigint;
    v_lease bigint;
    v_owned_count bigint;
    v_event bigint;
BEGIN
    IF p_account_id IS NULL OR NOT EXISTS (
       SELECT 1 FROM arbw.account WHERE account_id=p_account_id
    ) THEN RAISE EXCEPTION 'ARBW_ACCOUNT_UNKNOWN'; END IF;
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
        FROM arbw.article a WHERE a.account_id=p_account_id AND a.wp_post_id=p_wp_post_id;
    END IF;

    -- Corrupted item lineage: recover at most ONE lock demonstrably owned by
    -- this execution. Even if a candidate ID resolves to another article, the
    -- known owned lease is more authoritative. Never steal a foreign lease.
    SELECT count(*),min(l.article_id) INTO v_owned_count,v_lease
    FROM arbw.article_lock l
    JOIN arbw.article a ON a.article_id=l.article_id
    WHERE l.owner_execution_id=p_execution AND a.account_id=p_account_id;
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

REVOKE ALL ON FUNCTION arbw.record_safe_candidate_failure(uuid,bigint,bigint,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.record_safe_candidate_failure(uuid,bigint,bigint,text,text) TO db_sync;

CREATE OR REPLACE FUNCTION arbw.resume_if02_generation(
    p_execution uuid, p_account_id bigint, p_wp_post_id bigint, p_snapshot jsonb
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
    IF p_account_id IS NULL OR NOT EXISTS (
       SELECT 1 FROM arbw.account WHERE account_id=p_account_id
    ) THEN RAISE EXCEPTION 'ARBW_ACCOUNT_UNKNOWN'; END IF;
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
    WHERE a.account_id=p_account_id AND a.wp_post_id=p_wp_post_id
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

REVOKE ALL ON FUNCTION arbw.resume_if02_generation(uuid,bigint,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.resume_if02_generation(uuid,bigint,bigint,jsonb) TO db_sync;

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
    WHERE a.account_id=p_account_id AND a.wp_post_id=p_wp_post_id FOR UPDATE OF a,s;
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
        p_execution,p_account_id,p_wp_post_id,p_snapshot
    );
END;
$arbw_reconcile$;

REVOKE ALL ON FUNCTION arbw.reconcile_if02_generation(uuid,bigint,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION arbw.reconcile_if02_generation(uuid,bigint,bigint,jsonb) TO db_sync;

-- finish_if02_article keeps its article_id signature, but forwards its resolved account.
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
    v_account_id bigint;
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
    SELECT a.wp_post_id,a.account_id INTO STRICT v_wp_id,v_account_id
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
            p_execution,v_account_id,v_wp_id,'IF-02','ERR-03'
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
