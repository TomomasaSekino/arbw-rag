-- ND-SYNC-008..012/029: one SQL statement per Loop Over Items entry.
-- Binds execution_id UUID, account_id BIGINT, wp_post_id BIGINT (NULL for empty), difference.
-- The called function acquires + releases the article lock in one DB
-- transaction, or the whole call rolls back. No cross-node lock lease.
SELECT wp_post_id, outcome_code
FROM arbw.process_sync_candidate_lifecycle($1::uuid, $2::bigint, $3::bigint, $4::text);
