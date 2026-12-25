"""Offline renderer for migration 0017 (functions for the single ARBW workflow, #154)."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def render() -> str:
    template = (ROOT / "017_single_workflow.sql.in").read_text(encoding="utf-8")
    marker = "__SOURCE_SHA256_0017__"
    if template.count(marker) != 1:
        raise ValueError("ARBW_0017_SOURCE_INVALID")
    return template.replace(marker, hashlib.sha256(template.encode("utf-8")).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(render(), encoding="utf-8")
