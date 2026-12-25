SELECT article_id,generation_id,outcome_code FROM arbw.publish_tx07_verified($1::uuid,$2::bigint,$3::uuid,$4::bigint,$5::jsonb);
