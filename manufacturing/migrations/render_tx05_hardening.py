"""Render offline-only versioned migration 0005; production application needs Platform07 gates."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "005_tx05_hardening.sql.in"
INSTALL_SQL = ROOT.parent / "sql/sync_install_tx05_hardening.sql"
SQL_MARKER = "__TX05_HARDEN_INSTALL_SQL__"
DIGEST_MARKER = "__TX05_HARDEN_SOURCE_SHA256__"

def render() -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    source = INSTALL_SQL.read_text(encoding="utf-8")
    if (template.count(SQL_MARKER) != 1
            or template.count(DIGEST_MARKER) != 1
            or source.count("SECURITY INVOKER") != 4
            or source.count("REVOKE ALL ON FUNCTION") != 4
            or source.count("GRANT EXECUTE ON FUNCTION") != 4):
        raise ValueError("ARBW_TX05_HARDEN_SOURCE_INVALID")
    digest = hashlib.sha256((template + "\0" + source).encode("utf-8")).hexdigest()
    rendered = template.replace(SQL_MARKER, source).replace(DIGEST_MARKER, digest)
    if SQL_MARKER in rendered or DIGEST_MARKER in rendered:
        raise ValueError("ARBW_TX05_HARDEN_MARKER_INVALID")
    return rendered

def main() -> int:
    parser = argparse.ArgumentParser(description="Render migration 0005 only")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        args.output.write_text(render(), encoding="utf-8")
    except (ValueError, OSError):
        print("ARBW_TX05_HARDEN_RENDER_FAILED", file=sys.stderr)
        return 2
    print("ARBW_TX05_HARDEN_SQL_RENDERED")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
