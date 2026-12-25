-- Release a proven exclusion lock before persisting its failure; no publication change.
SELECT article_id,outcome_code,generation_id FROM arbw.finish_if02_article($1::uuid,$2::bigint,$3::uuid,'out_of_scope',NULL::jsonb);
