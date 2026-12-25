-- ND-SYNC-006: $1 account_id, all known articles for that account, separate from Data SQL-11 recovery query.
-- Read every arbw.article, including ST-03/PUB-02 and ST-06/PUB-03.
-- A single statement returns exactly one row, including an empty-table case.
-- Preserve bigint identifiers as decimal TEXT across JSON/JavaScript boundaries.
-- The LEFT JOIN makes missing article_state rows visible and fail-closed in
-- the candidate adapter, rather than silently dropping existing articles.
-- The statement is read-only. Do not add a state filter or LIMIT.

SELECT
    COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'article_id', a.article_id::text,
                'wp_post_id', a.wp_post_id::text,
                'baseline_exists', a.baseline_exists,
                'baseline_post_type', a.baseline_post_type,
                'baseline_status', a.baseline_status,
                'baseline_modified_at', a.baseline_modified_at,
                'state_code', s.state_code,
                'publication_code', s.publication_code,
                'phase_code', s.phase_code
            )
            ORDER BY a.wp_post_id
        ) FILTER (WHERE a.article_id IS NOT NULL),
        '[]'::jsonb
    ) AS known_articles,
    COUNT(a.article_id)::text AS known_item_count
FROM arbw.article AS a
LEFT JOIN arbw.article_state AS s
    ON s.article_id = a.article_id
WHERE a.account_id = $1::bigint;
