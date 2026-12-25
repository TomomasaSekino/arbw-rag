-- Exact search over the ACTIVE embedding condition of the approved model.
-- ready=false when that condition is missing or the query vector is not usable
-- (wrong length, a non-number, a non-finite value or all zeros: migration 0017).
WITH c AS (
  SELECT condition_id, dimensions FROM arbw.embedding_condition
  WHERE lifecycle_state='ACTIVE' AND provider_code=$3::text
    AND model_id=$4::text AND model_revision=$5::text
), ready AS (
  SELECT c.condition_id, $1::text::jsonb AS j FROM c
  WHERE arbw.is_usable_vector($1::text::jsonb, c.dimensions)
), q AS (
  SELECT (j::text)::public.vector AS v FROM ready
), eligible AS MATERIALIZED (
  SELECT a.wp_post_id, a.account_id, ch.chunk_index, ch.chunk_text, gm.title, gm.source_url,
         gm.wp_modified_at, gm.category_ids, gm.tag_ids, ce.embedding
  FROM ready
  JOIN arbw.chunk_embedding AS ce ON ce.condition_id=ready.condition_id
  JOIN arbw.chunk AS ch ON ch.chunk_id=ce.chunk_id
  JOIN arbw.article AS a ON a.current_generation_id=ch.generation_id
  JOIN arbw.generation AS g ON g.generation_id=a.current_generation_id
  JOIN arbw.generation_metadata AS gm ON gm.generation_id=g.generation_id
  WHERE g.published_at IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM arbw.search_suppression s WHERE s.article_id=a.article_id)
), hits AS (
  SELECT e.*, e.embedding <=> q.v AS distance FROM eligible e, q
  ORDER BY distance, wp_post_id, chunk_index, account_id
  LIMIT LEAST($2::int,5)
)
SELECT EXISTS (SELECT 1 FROM ready) AS ready,
       COALESCE((SELECT jsonb_agg(jsonb_build_object(
         'article_id', wp_post_id::text, 'chunk_index', chunk_index, 'text', chunk_text,
         'title', title, 'url', source_url,
         'wp_modified_at', to_char(wp_modified_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS"Z"'),
         'categories', category_ids, 'tags', tag_ids)
         ORDER BY distance, wp_post_id, chunk_index, account_id) FROM hits), '[]'::jsonb) AS results;
