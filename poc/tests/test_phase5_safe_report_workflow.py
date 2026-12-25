from __future__ import annotations

import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "docs" / "poc" / "Phase5_Formal_Run.json"
pytestmark = pytest.mark.repository_only


def test_phase5_formal_run_contract_points_to_verified_run() -> None:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    assert contract == {
        "run_id": "p5-34783842191-1",
        "target_commit": "7fc75975b22908c1cb249a72281b1d2056c117f0",
        "source_workflow_run": 34783842191,
        "status": "formal",
    }
