"""Render WBS-DATA-01 incremental migration 0002 (never connects to a DB).

Only a reviewed migrator environment may execute the rendered SQL after all
Platform 07 gates; this renderer itself cannot activate n8n or apply DDL.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "002_candidate_lifecycle.sql.in"
FUNCTION_SQL = ROOT.parent / "sql" / "sync_install_candidate_lifecycle.sql"
FUNCTION_MARKER = "__CANDIDATE_LIFECYCLE_SQL__"
HASH_MARKER = "__CANDIDATE_MIGRATION_SHA256__"


def render() -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    function_source = FUNCTION_SQL.read_text(encoding="utf-8")
    if (template.count(FUNCTION_MARKER) != 1
            or template.count(HASH_MARKER) != 1
            or "SECURITY INVOKER" not in function_source
            or "REVOKE ALL ON FUNCTION" not in function_source):
        raise ValueError("unsafe candidate migration source")
    digest = hashlib.sha256(
        (template + "\0" + function_source).encode("utf-8")
    ).hexdigest()
    content = template.replace(FUNCTION_MARKER, function_source)
    content = content.replace(HASH_MARKER, digest)
    if FUNCTION_MARKER in content or HASH_MARKER in content:
        raise ValueError("unreplaced candidate migration placeholder")
    return content


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate SQL without applying it")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        sql = render()
    except (ValueError, OSError):
        print("ARBW_CANDIDATE_MIGRATION_RENDER_FAILED", file=sys.stderr)
        return 2
    args.output.write_text(sql, encoding="utf-8")
    print("ARBW_CANDIDATE_MIGRATION_RENDERED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
