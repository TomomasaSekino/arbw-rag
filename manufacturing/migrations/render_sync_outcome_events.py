"""Migration 0013: event_log coverage for missing candidate result outcomes."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def render() -> str:
    template = (ROOT / "013_sync_outcome_events.sql.in").read_text(encoding="utf-8")
    install = (ROOT.parent / "sql/sync_install_outcome_events.sql").read_text(encoding="utf-8")
    if template.count("__INSTALL_0013__") != 1 or template.count("__SOURCE_SHA256_0013__") != 1:
        raise ValueError("ARBW_0013_SOURCE_INVALID")
    if install.count("CREATE OR REPLACE FUNCTION arbw.") != 1:
        raise ValueError("ARBW_0013_FUNCTION_SET_INVALID")
    digest = hashlib.sha256((template + "\0" + install).encode("utf-8")).hexdigest()
    return template.replace("__INSTALL_0013__", install).replace("__SOURCE_SHA256_0013__", digest)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(render(), encoding="utf-8")
