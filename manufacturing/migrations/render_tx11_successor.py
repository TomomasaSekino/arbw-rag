"""Render the TX11 successor migration offline, without DB access."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "010_tx11_successor.sql.in"
SOURCE = ROOT.parent / "sql/sync_install_tx11_successor.sql"

def render() -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    install = SOURCE.read_text(encoding="utf-8")
    a, b = "__TX11_INSTALL_SQL__", "__TX11_SOURCE_SHA256__"
    if (template.count(a) != 1 or template.count(b) != 1
            or install.count("CREATE OR REPLACE FUNCTION arbw.record_safe_candidate_failure(") != 1
            or install.count("SECURITY INVOKER") != 1):
        raise ValueError("ARBW_TX11_SOURCE_INVALID")
    digest = hashlib.sha256((template + "\0" + install).encode("utf-8")).hexdigest()
    return template.replace(a, install).replace(b, digest)

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(render(), encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
