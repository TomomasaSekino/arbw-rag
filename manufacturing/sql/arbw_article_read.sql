-- A03 article list and A04 article body from the published views; always one row.
SELECT l.articles, b.title, b.url, b.wp_modified_at, b.body, b.content_sha256
FROM (
  SELECT CASE WHEN $1::text='article_list' THEN (
    SELECT COALESCE(jsonb_agg(jsonb_build_object(
      'site_id',site_id,'wp_post_id',wp_post_id::text,'title',title,'url',url,
      'keyword',keyword,'keyword_source',keyword_source,'keyword_evidence',keyword_evidence)
      ORDER BY site_id,wp_post_id),'[]'::jsonb)
    FROM arbw.published_article_list) END AS articles
) AS l
LEFT JOIN arbw.published_article_body AS b
  ON $1::text='article_body' AND b.site_id=$2::text AND b.wp_post_id=$3::bigint;
