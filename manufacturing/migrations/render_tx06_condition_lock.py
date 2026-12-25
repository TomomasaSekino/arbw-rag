"""Migration 0014: redefine TX06 with only the invalid row-lock removed."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCK_CLAUSE = " FOR SHARE OF ec;"
MIGRATION_ID = "0014_tx06_condition_lock"

def render() -> str:
    template = (ROOT / "014_tx06_condition_lock.sql.in").read_text(encoding="utf-8")
    source = (ROOT.parent / "sql/sync_install_tx06_embeddings.sql").read_text(encoding="utf-8")
    if (template.count("__INSTALL_0014__") != 1 or
            template.count("__SOURCE_SHA256_0014__") != 1 or
            source.count(LOCK_CLAUSE) != 1 or
            source.count("CREATE OR REPLACE FUNCTION arbw.commit_tx06_embeddings(") != 1 or
            source.count("SECURITY INVOKER") != 1 or
            source.count("REVOKE ALL ON FUNCTION") != 1 or
            source.count("GRANT EXECUTE ON FUNCTION") != 1):
        raise ValueError("ARBW_0014_SOURCE_INVALID")
    fixed = source.replace(LOCK_CLAUSE, ";")
    if fixed == source or "FOR SHARE OF ec" in fixed:
        raise ValueError("ARBW_0014_LOCK_STILL_PRESENT")
    digest = hashlib.sha256((template + "\0" + source).encode("utf-8")).hexdigest()
    return template.replace("__INSTALL_0014__", fixed).replace("__SOURCE_SHA256_0014__", digest)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(render(), encoding="utf-8")
