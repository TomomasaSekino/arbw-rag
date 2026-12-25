SELECT article_id,outcome_code,generation_id FROM arbw.finish_if02_article($1::uuid,$2::bigint,$3::uuid,'in_scope',$4::jsonb);
