"""Offline renderer for migration 0012 (D1/D2 only)."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def render() -> str:
    template=(ROOT/"012_retry_public_list.sql.in").read_text(encoding="utf-8")
    install=(ROOT.parent/"sql/sync_install_retry_public_list.sql").read_text(encoding="utf-8")
    if template.count("__INSTALL_0012__")!=1 or template.count("__SOURCE_SHA256_0012__")!=1:
        raise ValueError("ARBW_0012_SOURCE_INVALID")
    if install.count("CREATE OR REPLACE FUNCTION arbw.")!=3:
        raise ValueError("ARBW_0012_FUNCTION_SET_INVALID")
    digest=hashlib.sha256((template+"\0"+install).encode("utf-8")).hexdigest()
    return template.replace("__INSTALL_0012__",install).replace("__SOURCE_SHA256_0012__",digest)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    a.output.write_text(render(),encoding="utf-8")
