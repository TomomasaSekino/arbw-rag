-- One site's run: record the run and read every known article of the site (migration 0017).
SELECT account_id, known
FROM arbw.start_site_run($1::uuid, $2::text, $3::text);
