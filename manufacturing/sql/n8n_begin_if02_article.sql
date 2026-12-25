SELECT article_id,owner_token,outcome_code FROM arbw.begin_if02_article($1::uuid,$2::bigint,$3::bigint);
