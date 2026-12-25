"""Build incremental SQL migration 0003; never connect or apply.

The operation is deliberately limited to rendering versioned SQL from source.
The production migrator must separately satisfy all Platform 07 gates.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "003_if02_long_lifecycle.sql.in"
SOURCE = HERE.parent / "sql/sync_install_if02_long_lifecycle.sql"
SQL_MARKER = "__IF02_LONG_LIFECYCLE_SQL__"
HASH_MARKER = "__IF02_MIGRATION_SHA256__"


def render() -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    original = SOURCE.read_text(encoding="utf-8")
    if (template.count(SQL_MARKER) != 1 or template.count(HASH_MARKER) != 1
            or original.count("SECURITY INVOKER") != 3
            or original.count("REVOKE ALL ON FUNCTION") != 3
            or original.count("GRANT EXECUTE ON FUNCTION") != 3):
        raise ValueError("unsafe IF-02 migration contract")
    digest = hashlib.sha256((template + "\0" + original).encode("utf-8")).hexdigest()
    sql = template.replace(SQL_MARKER, original)
    sql = sql.replace(HASH_MARKER, digest)
    if SQL_MARKER in sql or HASH_MARKER in sql:
        raise ValueError("migration template was not completely rendered")
    return sql


def main() -> int:
    parser = argparse.ArgumentParser(description="Render migration 0003 only")
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    try:
        rendered = render()
    except (ValueError, OSError):
        print("ARBW_IF02_MIGRATION_RENDER_FAILED", file=sys.stderr)
        return 2
    options.output.write_text(rendered, encoding="utf-8")
    print("ARBW_IF02_MIGRATION_RENDERED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
