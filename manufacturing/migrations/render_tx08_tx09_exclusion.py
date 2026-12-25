"""Render source-bound versioned out-of-scope exclusion SQL; never apply."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parent
TEMPLATE=ROOT/"008_tx08_tx09_exclusion.sql.in"
INSTALL=ROOT.parent/"sql/sync_install_tx08_tx09_exclusion.sql"
SQL_MARKER="__TX08_TX09_INSTALL_SQL__"
DIGEST_MARKER="__TX08_TX09_SOURCE_SHA256__"

def render() -> str:
    template=TEMPLATE.read_text(encoding="utf-8")
    source=INSTALL.read_text(encoding="utf-8")
    if (template.count(SQL_MARKER)!=1
        or template.count(DIGEST_MARKER)!=1
        or source.count("SECURITY INVOKER")!=2
        or source.count("REVOKE ALL ON FUNCTION")!=2
        or source.count("GRANT EXECUTE ON FUNCTION")!=2):
        raise ValueError("ARBW_TX08_TX09_SOURCE_INVALID")
    digest=hashlib.sha256((template+"\\0"+source).encode("utf-8")).hexdigest()
    return template.replace(SQL_MARKER,source).replace(DIGEST_MARKER,digest)

def main() -> int:
    parser=argparse.ArgumentParser(description="Render offline TX-08/09")
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    try:
        args.output.write_text(render(),encoding="utf-8")
    except (OSError,ValueError):
        print("ARBW_TX08_TX09_RENDER_FAILED",file=sys.stderr)
        return 2
    print("ARBW_TX08_TX09_SQL_RENDERED")
    return 0

if __name__=="__main__":
    raise SystemExit(main())
