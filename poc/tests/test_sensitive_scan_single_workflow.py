"""The single ARBW workflow's SQL is exempt from the full-query check only when exact (#154)."""
from __future__ import annotations

import json
from pathlib import Path

from arbw_poc.sensitive_scan import (
    QUERY_FIELD, SINGLE_WORKFLOW, SINGLE_WORKFLOW_SQL_SOURCES, scan_paths,
)


def test_single_workflow_sql_is_exact_and_scoped(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    for source in SINGLE_WORKFLOW_SQL_SOURCES.values():
        copy = tmp_path / source
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes((root / source).read_bytes())
    target = tmp_path / SINGLE_WORKFLOW
    target.parent.mkdir(parents=True, exist_ok=True)
    original = json.loads((root / SINGLE_WORKFLOW).read_text(encoding="utf-8"))

    def flagged(payload):
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return (SINGLE_WORKFLOW, "full query") in scan_paths(tmp_path)

    assert not flagged(original)
    for name in ("Save article", "Apply migration"):
        node = next(n for n in original["nodes"] if n["name"] == name)
        approved = node["parameters"][QUERY_FIELD]
        node["parameters"][QUERY_FIELD] = approved + " "
        assert flagged(original), name
        node["parameters"][QUERY_FIELD] = approved
    extra = dict(next(n for n in original["nodes"] if n["name"] == "Save article"))
    extra["name"] = "Unexpected query"
    original["nodes"].append(extra)
    assert flagged(original)
    # The same content under any other path gets no exemption.
    original["nodes"].pop()
    other = tmp_path / "manufacturing/n8n/other.json"
    other.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
    assert (Path("manufacturing/n8n/other.json"), "full query") in scan_paths(tmp_path)
