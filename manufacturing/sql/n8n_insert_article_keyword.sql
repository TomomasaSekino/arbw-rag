WITH req AS (SELECT $1::jsonb AS j),
ins AS (
  INSERT INTO arbw.article_keyword(article_id,keyword,source,evidence)
  SELECT a.article_id,r.j->>'keyword',r.j->>'source',r.j->'evidence'
  FROM req r
  JOIN arbw.account ac ON ac.site_id=r.j->>'site_id'
  JOIN arbw.article a ON a.account_id=ac.account_id AND a.wp_post_id=(r.j->>'wp_post_id')::bigint
  JOIN arbw.generation g ON g.generation_id=a.current_generation_id AND g.article_id=a.article_id
  JOIN arbw.generation_work gw ON gw.generation_id=g.generation_id
  WHERE g.published_at IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM arbw.search_suppression s WHERE s.article_id=a.article_id)
    AND (r.j->>'content_sha256' IS NULL OR gw.content_sha256=r.j->>'content_sha256')
  ON CONFLICT(article_id) DO NOTHING
  RETURNING article_id
)
SELECT count(*)::int AS inserted FROM ins;