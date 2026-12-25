-- Hide articles missing from the complete public list, then finish the run (migration 0017).
SELECT execution_id, result_code, excluded_count
FROM arbw.finish_site_run($1::uuid, $2::bigint, $3::jsonb, $4::text, $5::integer, $6::integer, $7::integer, $8::integer);
