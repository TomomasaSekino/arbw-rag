SELECT article_id,outcome_code,event_id FROM arbw.record_safe_candidate_failure($1::uuid,$2::bigint,$3::bigint,$4::text,$5::text);
