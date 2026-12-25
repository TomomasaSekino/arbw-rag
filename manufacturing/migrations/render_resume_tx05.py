"""Build versioned migration 0004 SQL without connecting to a database.

The actual PostgreSQL deployment requires a separate Human-reviewed Platform
07 gate, migration role, backup/restore evidence and controlled execution.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "004_verified_resume_tx05.sql.in"
INSTALL_SQL = ROOT.parent / "sql/sync_install_tx03_tx05.sql"
SQL_MARKER = "__TX03_TX05_INSTALL_SQL__"
DIGEST_MARKER = "__TX03_TX05_SOURCE_SHA256__"


def render() -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    source = INSTALL_SQL.read_text(encoding="utf-8")
    if (template.count(SQL_MARKER) != 1
            or template.count(DIGEST_MARKER) != 1
            or source.count("SECURITY INVOKER") != 3
            or source.count("REVOKE ALL ON FUNCTION") != 3
            or source.count("GRANT EXECUTE ON FUNCTION") != 3):
        raise ValueError("ARBW_TX03_TX05_MIGRATION_SOURCE_INVALID")
    digest = hashlib.sha256(
        (template + "\0" + source).encode("utf-8")
    ).hexdigest()
    rendered = template.replace(SQL_MARKER, source)
    rendered = rendered.replace(DIGEST_MARKER, digest)
    if SQL_MARKER in rendered or DIGEST_MARKER in rendered:
        raise ValueError("ARBW_TX03_TX05_MIGRATION_MARKER_INVALID")
    return rendered


def main() -> int:
    parser = argparse.ArgumentParser(description="Render migration 0004 only")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        text = render()
        args.output.write_text(text, encoding="utf-8")
    except (ValueError, OSError):
        print("ARBW_TX03_TX05_RENDER_FAILED", file=sys.stderr)
        return 2
    print("ARBW_TX03_TX05_SQL_RENDERED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
