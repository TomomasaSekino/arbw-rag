-- FR-16: Associate each independently finalized sync_run with its public site.
-- Existing event_log only; no schema or role changes.
INSERT INTO arbw.event_log (
    execution_id, request_id, component_code, function_id,
    event_code, result_code, stage, safe_detail
) VALUES (
    $1::uuid, $1::uuid, 'CMP-06', 'FR-16',
    'site_run_started', 'RUNNING', 'ND-SYNC-004',
    jsonb_build_object('site_id', $2::text, 'account_id', $3::bigint::text)
)
RETURNING event_id::text AS event_id;
