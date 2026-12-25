SELECT article_id,outcome_code FROM arbw.tx09_finalize_out_of_scope($1::uuid,$2::bigint,$3::uuid,$4::jsonb);
