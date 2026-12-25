SELECT COALESCE(jsonb_agg(jsonb_build_object(
  'site_id',site_id,'wp_post_id',wp_post_id::text,'title',title,'url',url,
  'keyword',keyword,'keyword_source',keyword_source,'keyword_evidence',keyword_evidence)
  ORDER BY site_id,wp_post_id),'[]'::jsonb) AS articles
FROM arbw.published_article_list;