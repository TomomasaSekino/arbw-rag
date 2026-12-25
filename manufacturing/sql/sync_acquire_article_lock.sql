-- ND-SYNC-010 / Data SQL-02 / TX-02: acquire only for a RUNNING owner.
-- $1 article_id bigint, $2 execution_id UUID.
-- Lock the owning sync_run FOR SHARE: its terminal UPDATE uses FOR UPDATE.
-- Thus acquisition and terminalization serialize on the SAME run row.
-- One row = acquired. Zero rows = contention OR an inactive/missing run:
-- caller must distinguish this before recording ND-SYNC-012 lock_skipped.
-- A stale lock is NEVER taken over here; NOPEN-02 is still unresolved.
WITH active_owner AS MATERIALIZED (
    SELECT r.execution_id
    FROM arbw.sync_run AS r
    WHERE r.execution_id = $2::uuid
      AND r.result_code = 'RUNNING'
      AND r.ended_at IS NULL
    FOR SHARE
), acquired AS (
    INSERT INTO arbw.article_lock (
        article_id, owner_execution_id, owner_token
    )
    SELECT $1::bigint, active_owner.execution_id, gen_random_uuid()
    FROM active_owner
    ON CONFLICT (article_id) DO NOTHING
    RETURNING article_id, owner_token
)
SELECT article_id::text AS article_id, owner_token::text AS owner_token
FROM acquired;
