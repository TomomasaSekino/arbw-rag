-- Save one article in one transaction (migration 0017). JSON null chunks/embeddings = body unchanged.
SELECT wp_post_id, outcome_code, generation_id
FROM arbw.save_article_generation($1::uuid, $2::bigint, $3::bigint, $4::jsonb, $5::jsonb, $6::jsonb, $7::jsonb);
