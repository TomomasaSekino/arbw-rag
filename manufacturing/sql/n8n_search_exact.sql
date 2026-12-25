WITH eligible AS MATERIALIZED (
  SELECT a.wp_post_id, a.account_id, c.chunk_index, c.chunk_text AS content,
         gm.title, gm.source_url AS url, gm.wp_modified_at, gm.category_ids AS categories,
         gm.tag_ids AS tags, ce.embedding
  FROM arbw.article AS a
  JOIN arbw.generation AS g ON g.generation_id=a.current_generation_id
  JOIN arbw.chunk AS c ON c.generation_id=g.generation_id
  JOIN arbw.chunk_embedding AS ce ON ce.chunk_id=c.chunk_id
  JOIN arbw.generation_metadata AS gm ON gm.generation_id=g.generation_id
  JOIN arbw.embedding_condition AS ec ON ec.condition_id=ce.condition_id
  WHERE a.current_generation_id=c.generation_id
    AND g.published_at IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM arbw.search_suppression s WHERE s.article_id=a.article_id)
    AND ec.lifecycle_state='ACTIVE' AND ce.condition_id=$2::bigint
), scored AS (
  SELECT *, embedding <=> $1::public.vector AS distance FROM eligible
)
SELECT wp_post_id::text AS article_id, chunk_index, content, title, url,
       to_char(wp_modified_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS"Z"') AS wp_modified_at,
       categories, tags
FROM scored ORDER BY distance,wp_post_id,chunk_index,account_id
LIMIT LEAST($3::int,5);