from pathlib import Path

import pytest

from arbw_poc.phase4_common import PHASE4_CONFIG, PHASE4_RESULT_LIMIT
from arbw_poc.phase5_final import _classify


ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "poc" / "arbw_poc" / "phase5_final.py"
CONTRACT = ROOT / "docs" / "poc" / "Phase5_Evidence_Contract.md"
pytestmark = pytest.mark.repository_only


def test_phase5_fixed_candidate_and_limit_match_adopted_phase3_values() -> None:
    assert PHASE4_CONFIG.config_id == "chunk700-overlap0"
    assert PHASE4_RESULT_LIMIT == 5


def test_phase5_classification_does_not_turn_nonformal_run_into_rejection() -> None:
    assert _classify(False, True) == "additional_measurement_required"
    assert _classify(False, False) == "additional_measurement_required"
    assert _classify(True, True) == "adopted"
    assert _classify(True, False) == "rejected"


def test_phase5_runner_retains_request_level_if03_evidence_and_restores_runtime() -> None:
    source = RUNNER.read_text(encoding="utf-8")
    assert '"requests": recorder.records' in source
    assert "await restore_runtime(" in source
    assert 'result["restore_status"] = RESTORE_COMPLETED' in source
    assert '"remaining_open": True' in source


def test_phase5_contract_keeps_existing_thresholds_and_nopen02_open() -> None:
    text = CONTRACT.read_text(encoding="utf-8")
    assert "`chunk700-overlap0`" in text
    assert "`18/20`" in text
    assert "`2,000 ms`" in text
    assert "`30,000 ms`" in text
    assert "`NOPEN-02` 全体を解決済みにしない" in text
