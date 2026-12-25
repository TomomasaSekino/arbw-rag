"""Offline TX11 migration contract tests."""
from manufacturing.migrations.render_tx11_successor import render

def test_0010_tx11_render_is_source_bound_and_versioned():
    text = render()
    assert text == render()
    assert "0009_safe_candidate_failure" in text
    assert "0010_tx11_successor" in text
    assert "ARBW_MIGRATION_ROLE_REQUIRED" in text
    assert "pg_try_advisory_xact_lock" in text
    assert "__TX11_INSTALL_SQL__" not in text
    assert "__TX11_SOURCE_SHA256__" not in text
    assert text.rstrip().endswith("COMMIT;")
