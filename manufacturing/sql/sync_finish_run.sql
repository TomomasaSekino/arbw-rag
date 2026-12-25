-- ND-SYNC-031 / DATA-11: finish a RUNNING run once, with owner-lock gate.
-- $1 execution UUID; $2 final result; $3 target; $4 updated; $5 excluded;
-- $6 error; $7 skipped. Only SUCCESS/PARTIAL_FAILURE/FAILURE accepted.
-- Requires installation of sync_install_run_finalization_guard.sql following
-- the approved Data DDL. All count and result validation occurs inside it.
-- A SUCCESS/PARTIAL_FAILURE with ANY outstanding owned lock returns ZERO ROWS.
-- FAILURE is allowed to record abnormal termination with owned locks still
-- visible for safe operator-controlled recovery; locks are NEVER force-deleted.
-- A zero-row result is NOT successful finalization.
SELECT execution_id, result_code
FROM arbw.finish_sync_run_guarded(
    $1::uuid, $2::text, $3::integer, $4::integer, $5::integer,
    $6::integer, $7::integer
);
