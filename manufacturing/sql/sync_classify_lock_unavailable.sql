-- ND-SYNC-011 / LOCK-03: use ONLY after SQL-02 returned zero rows.
-- $1 execution_id UUID, $2 article_id bigint.
-- Zero rows on acquisition may mean a contested lock OR an inactive run.
-- Misreporting an inactive run as normal skipped work is prohibited.
-- Returns exactly one safe classification and no owner token.
SELECT CASE
    WHEN r.execution_id IS NULL
      OR r.result_code <> 'RUNNING'
      OR r.ended_at IS NOT NULL
      THEN 'run_inactive'
    WHEN l.article_id IS NOT NULL
      THEN 'lock_busy'
    ELSE 'unresolved'
END AS lock_unavailable_reason
FROM (SELECT $1::uuid AS execution_id, $2::bigint AS article_id) AS args
LEFT JOIN arbw.sync_run AS r ON r.execution_id = args.execution_id
LEFT JOIN arbw.article_lock AS l ON l.article_id = args.article_id;
