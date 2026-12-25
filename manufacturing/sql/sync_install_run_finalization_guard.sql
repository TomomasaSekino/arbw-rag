-- WF-SYNC-01 lifecycle gate; install after Data DDL-01/02/06.
-- Incremental SQL extension, NOT the complete WBS-DATA-01 migration.
-- Function body is required because two different READ COMMITTED statements
-- are necessary after the sync_run FOR UPDATE lock has been acquired: a
-- concurrent article_lock INSERT may commit while the caller is waiting.
-- One-statement UPDATE/NOT EXISTS risks inspecting a stale statement snapshot.
-- The function never deletes or alters an article or its lock.
CREATE OR REPLACE FUNCTION arbw.finish_sync_run_guarded(
    p_execution_id uuid,
    p_result_code text,
    p_target_count integer,
    p_updated_count integer,
    p_excluded_count integer,
    p_error_count integer,
    p_skipped_count integer
)
RETURNS TABLE (execution_id text, result_code text)
LANGUAGE plpgsql
AS $arbw_finish_guard$
BEGIN
    IF p_result_code IS NULL
       OR p_result_code NOT IN ('SUCCESS', 'PARTIAL_FAILURE', 'FAILURE')
       OR p_target_count IS NULL OR p_target_count < 0
       OR p_updated_count IS NULL OR p_updated_count < 0
       OR p_excluded_count IS NULL OR p_excluded_count < 0
       OR p_error_count IS NULL OR p_error_count < 0
       OR p_skipped_count IS NULL OR p_skipped_count < 0
    THEN
        RETURN;
    END IF;

    -- Serializes with sync_acquire_article_lock.sql (FOR SHARE) on owner.
    PERFORM 1
    FROM arbw.sync_run AS r
    WHERE r.execution_id = p_execution_id
      AND r.result_code = 'RUNNING'
      AND r.ended_at IS NULL
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN;
    END IF;

    -- This query runs *after* FOR UPDATE acquired, using a fresh
    -- READ COMMITTED statement snapshot inside PL/pgSQL.
    -- SUCCESS and PARTIAL_FAILURE must not leave owned locks behind.
    -- FAILURE may be recorded with surviving locks for later admin recovery:
    -- lock rows stay untouched; no silent forced unlock.
    IF p_result_code <> 'FAILURE'
       AND EXISTS (
           SELECT 1
           FROM arbw.article_lock AS l
           WHERE l.owner_execution_id = p_execution_id
       )
    THEN
        RETURN;
    END IF;

    UPDATE arbw.sync_run AS r
    SET ended_at = CURRENT_TIMESTAMP,
        result_code = p_result_code,
        target_count = p_target_count,
        updated_count = p_updated_count,
        excluded_count = p_excluded_count,
        error_count = p_error_count,
        skipped_count = p_skipped_count
    WHERE r.execution_id = p_execution_id
      AND r.result_code = 'RUNNING'
      AND r.ended_at IS NULL;

    RETURN QUERY
    SELECT r.execution_id::text, r.result_code
    FROM arbw.sync_run AS r
    WHERE r.execution_id = p_execution_id
      AND r.result_code = p_result_code
      AND r.ended_at IS NOT NULL;
END;
$arbw_finish_guard$;
