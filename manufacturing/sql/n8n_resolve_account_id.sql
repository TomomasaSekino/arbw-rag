-- 0011 site identity is assigned in PostgreSQL.
SELECT arbw.resolve_account_id($1::text)::text AS account_id;
