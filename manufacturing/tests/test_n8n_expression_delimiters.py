"""Regression check for premature n8n expression delimiters."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def expressions(value, path):
    if isinstance(value, str) and value.startswith("="):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from expressions(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from expressions(item, f"{path}[{index}]")


def test_n8n_expression_delimiters():
    workflows = sorted((ROOT / "n8n").rglob("wf_*.json"))
    assert [w.name for w in workflows] == ["wf_arbw.json"]
    invalid = [
        path
        for workflow in workflows
        for path, expression in expressions(json.loads(workflow.read_text()), workflow.name)
        if expression.count("{{") != expression.count("}}")
    ]
    assert not invalid, invalid
