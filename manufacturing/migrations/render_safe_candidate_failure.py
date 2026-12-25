"""Render a source-bound migration; never connect to a database."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "009_safe_candidate_failure.sql.in"
INSTALL = ROOT.parent / "sql/sync_install_safe_candidate_failure.sql"

def render() -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    source = INSTALL.read_text(encoding="utf-8")
    a, b = "__SAFE_CANDIDATE_INSTALL_SQL__", "__SAFE_CANDIDATE_SOURCE_SHA256__"
    if (template.count(a) != 1 or template.count(b) != 1
            or source.count("SECURITY INVOKER") != 3
            or source.count("REVOKE ALL ON FUNCTION") != 2
            or source.count("GRANT EXECUTE ON FUNCTION") != 2):
        raise ValueError("ARBW_SAFE_FAILURE_SOURCE_INVALID")
    digest = hashlib.sha256((template + "\0" + source).encode("utf-8")).hexdigest()
    return template.replace(a, source).replace(b, digest)

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(render(), encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
