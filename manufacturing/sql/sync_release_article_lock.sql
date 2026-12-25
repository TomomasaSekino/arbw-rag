-- ND-SYNC-029 / Data SQL-03 / TX-12 / LOCK-05.
-- $1 article_id bigint, $2 owner_token UUID. Never release another owner.
-- Zero rows means not owned / already released; do not change article_state.
DELETE FROM arbw.article_lock
WHERE article_id = $1::bigint
  AND owner_token = $2::uuid
RETURNING article_id::text AS article_id;
