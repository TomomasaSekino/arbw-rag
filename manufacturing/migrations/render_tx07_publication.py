"""Offline deterministic rendering of versioned TX-07 migration."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parent
TEMPLATE=ROOT/"007_tx07_publication.sql.in"
INSTALL=ROOT.parent/"sql/sync_install_tx07_publication.sql"
SQL_MARKER="__TX07_INSTALL_SQL__"
DIGEST_MARKER="__TX07_SOURCE_SHA256__"

def render() -> str:
    template=TEMPLATE.read_text(encoding="utf-8")
    source=INSTALL.read_text(encoding="utf-8")
    if (template.count(SQL_MARKER)!=1 or template.count(DIGEST_MARKER)!=1
        or source.count("SECURITY INVOKER")!=1
        or source.count("REVOKE ALL ON FUNCTION")!=1
        or source.count("GRANT EXECUTE ON FUNCTION")!=1):
        raise ValueError("ARBW_TX07_MIGRATION_SOURCE_INVALID")
    digest=hashlib.sha256((template+"\\0"+source).encode("utf-8")).hexdigest()
    return template.replace(SQL_MARKER,source).replace(DIGEST_MARKER,digest)

def main() -> int:
    parser=argparse.ArgumentParser(description="Render TX-07, never apply it")
    parser.add_argument("--output",required=True,type=Path)
    options=parser.parse_args()
    try:
        options.output.write_text(render(),encoding="utf-8")
    except (OSError,ValueError):
        print("ARBW_TX07_RENDER_FAILED",file=sys.stderr)
        return 2
    print("ARBW_TX07_SQL_RENDERED")
    return 0

if __name__=="__main__":
    raise SystemExit(main())
