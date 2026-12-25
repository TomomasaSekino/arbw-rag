SELECT generation_id,phase_code,embedding_count FROM arbw.commit_tx06_embeddings($1::uuid,$2::bigint,$3::uuid,$4::bigint,$5::bigint,$6::text,$7::text,$8::text,$9::jsonb);
