-- ND-SYNC-009 / Data SQL-01 / TX-01.
-- Atomically create or find one article and its article_state.
-- $1 account_id bigint, $2 positive wp_post_id bigint. Return text to avoid JS precision loss.
WITH a AS (
    INSERT INTO arbw.article (account_id,wp_post_id)
    VALUES ($1::bigint,$2::bigint)
    ON CONFLICT (account_id,wp_post_id)
    DO UPDATE SET updated_at = arbw.article.updated_at
    RETURNING article_id
), s AS (
    INSERT INTO arbw.article_state (article_id)
    SELECT article_id FROM a
    ON CONFLICT (article_id) DO NOTHING
    RETURNING article_id
)
SELECT a.article_id::text AS article_id
FROM a;
