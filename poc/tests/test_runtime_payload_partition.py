from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SMOKE_SCRIPT = ROOT / "poc" / "scripts" / "wordpress_real_article_smoke.sh"
REPOSITORY_ONLY_TESTS = (
    ROOT / "poc" / "tests" / "test_phase3_evidence_v2.py",
    ROOT / "poc" / "tests" / "test_workflows.py",
)
pytestmark = pytest.mark.repository_only


def test_wordpress_smoke_runtime_test_partition_matches_deployment_payload() -> None:
    smoke = SMOKE_SCRIPT.read_text(encoding="utf-8")

    # The runtime payload intentionally contains only pyproject.toml and poc/.
    # Tests that require docs/ or .github/ therefore belong to repository CI,
    # not the deployed PoC VM verification suite.
    assert 'git archive "$TARGET_COMMIT" pyproject.toml poc' in smoke
    assert "-m 'not repository_only'" in smoke

    for path in REPOSITORY_ONLY_TESTS:
        content = path.read_text(encoding="utf-8")
        assert "pytestmark = pytest.mark.repository_only" in content
