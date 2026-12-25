-- ND-SYNC-004 / DATA-11: one immutable run identity. Parameters:
-- $1 execution_id UUID, $2 trigger_type, $3 mode. No secret values.
-- Duplicate execution_id is an error, never a silent successful restart.
INSERT INTO arbw.sync_run (execution_id, trigger_type, mode)
VALUES ($1::uuid, $2::text, $3::text)
RETURNING execution_id::text AS execution_id, result_code;
