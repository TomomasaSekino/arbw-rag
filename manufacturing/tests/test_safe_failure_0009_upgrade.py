"""Migration 0009 contract without the discarded Lima deployment script."""
from pathlib import Path
import re
from manufacturing.migrations.render_safe_candidate_failure import render

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "manufacturing/migrations/009_safe_candidate_failure.sql.in"

def test_migration_template_guards_versions():
    text = MIGRATION.read_text(encoding="utf-8")
    assert re.search(r"migration_id='0008_tx08_tx09_exclusion'", text)
    assert "ARBW_MIGRATION_ROLE_REQUIRED" in text
    assert "pg_try_advisory_xact_lock" in text
    assert "0009_safe_candidate_failure" in text

def test_0009_render_is_source_bound_and_reproducible():
    result = render()
    assert result == render()
    assert "BEGIN;" in result and result.rstrip().endswith("COMMIT;")
    assert "__SAFE_CANDIDATE_FAILURE_SQL__" not in result
