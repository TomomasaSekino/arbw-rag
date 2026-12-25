SELECT generation_id,phase_code,chunk_count FROM arbw.commit_tx05_chunks($1::uuid,$2::bigint,$3::uuid,$4::bigint,$5::text,$6::jsonb);
