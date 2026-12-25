-- ND-SYNC-012 / STAT-03: append-only safe event for a contested lock.
-- $1 execution_id UUID; $2 article_id bigint.
-- NEVER persist or print an owner token, user content, endpoint or secret.
INSERT INTO arbw.event_log (
    execution_id, article_id, component_code, function_id,
    event_code, result_code, stage, safe_detail
)
VALUES (
    $1::uuid, $2::bigint, 'CMP-06', 'STAT-03',
    'lock_skipped', 'SKIPPED', 'ND-SYNC-012', '{}'::jsonb
)
RETURNING event_id::text AS event_id;
