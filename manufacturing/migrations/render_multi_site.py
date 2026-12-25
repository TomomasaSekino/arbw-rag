"""Offline renderer for the 0011 multi-site migration."""
from __future__ import annotations
import hashlib
import argparse
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def render() -> str:
    template=(ROOT/"011_multi_site.sql.in").read_text(encoding="utf-8")
    install=(ROOT.parent/"sql/sync_install_multi_site.sql").read_text(encoding="utf-8")
    a,b="__MULTISITE_INSTALL_SQL__","__MULTISITE_SOURCE_SHA256__"
    if template.count(a)!=1 or template.count(b)!=1:
        raise ValueError("ARBW_MULTISITE_SOURCE_INVALID")
    digest=hashlib.sha256((template+"\0"+install).encode("utf-8")).hexdigest()
    return template.replace(a,install).replace(b,digest)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.write_text(render(),encoding="utf-8")
