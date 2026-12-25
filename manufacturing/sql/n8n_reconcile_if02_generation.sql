SELECT article_id,owner_token,generation_id,phase_code,outcome_code FROM arbw.reconcile_if02_generation($1::uuid,$2::bigint,$3::bigint,$4::jsonb);
