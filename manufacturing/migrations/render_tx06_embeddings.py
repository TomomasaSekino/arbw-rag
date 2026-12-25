"""Offline-only source-bound TX-06 migration rendering; never executes DB."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parent
TEMPLATE=ROOT/"006_tx06_embeddings.sql.in"
INSTALL=ROOT.parent/"sql/sync_install_tx06_embeddings.sql"
INSERT_MARKER="__TX06_EMBEDDING_INSTALL_SQL__"
HASH_MARKER="__TX06_EMBEDDING_SOURCE_SHA256__"

def render() -> str:
    template=TEMPLATE.read_text(encoding="utf-8")
    source=INSTALL.read_text(encoding="utf-8")
    if (template.count(INSERT_MARKER)!=1
        or template.count(HASH_MARKER)!=1
        or source.count("SECURITY INVOKER")!=1
        or source.count("REVOKE ALL ON FUNCTION")!=1
        or source.count("GRANT EXECUTE ON FUNCTION")!=1):
        raise ValueError("ARBW_TX06_SOURCE_INVALID")
    digest=hashlib.sha256((template+"\\0"+source).encode("utf-8")).hexdigest()
    return template.replace(INSERT_MARKER,source).replace(HASH_MARKER,digest)

def main() -> int:
    parser=argparse.ArgumentParser(description="Render versioned TX-06 only")
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    try:
        args.output.write_text(render(),encoding="utf-8")
    except (ValueError,OSError):
        print("ARBW_TX06_RENDER_FAILED",file=sys.stderr)
        return 2
    print("ARBW_TX06_SQL_RENDERED")
    return 0

if __name__=="__main__":
    raise SystemExit(main())
