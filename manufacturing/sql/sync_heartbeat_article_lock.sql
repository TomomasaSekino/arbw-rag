-- ND-SYNC-010/013/019/023/026/027 / Data SQL-13 / LOCK-07.
-- $1 article_id bigint, $2 owner execution_id UUID, $3 owner_token UUID.
-- Zero rows = ownership lost: fail the article, do not write its state.
UPDATE arbw.article_lock
SET heartbeat_at = CURRENT_TIMESTAMP
WHERE article_id = $1::bigint
  AND owner_execution_id = $2::uuid
  AND owner_token = $3::uuid
RETURNING article_id::text AS article_id;
