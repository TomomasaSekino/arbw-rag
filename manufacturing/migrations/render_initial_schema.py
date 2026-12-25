"""Render the WBS-DATA-01 initial schema. This program NEVER connects to a DB.

It requires an explicit reviewed dimension and writes only a migration SQL file.
There is no default dimension; CI's tiny dimension is synthetic fixture data.
The SQL itself verifies the migration role and pgvector bootstrap gate.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "001_initial_schema.sql.in"
RUN_GUARD = HERE.parent / "sql" / "sync_install_run_finalization_guard.sql"
DIMENSION_PLACEHOLDER = "__EMBEDDING_DIMENSION__"
FUNCTION_PLACEHOLDER = "__RUN_FINALIZATION_GUARD_SQL__"
DIGEST_PLACEHOLDER = "__MIGRATION_SOURCE_SHA256__"


class MigrationInputError(ValueError):
    """Fail closed without echoing candidate config or credentials."""


def render(dimension: str) -> str:
    if not isinstance(dimension, str) or not re.fullmatch(r"[1-9][0-9]{0,3}", dimension):
        raise MigrationInputError("invalid approved vector dimension")
    numeric = int(dimension)
    # HNSW on the pgvector 'vector' type has a 2,000 dimension index limit.
    if numeric > 2000:
        raise MigrationInputError("vector dimension exceeds HNSW index limit")

    template = TEMPLATE.read_text(encoding="utf-8")
    guard = RUN_GUARD.read_text(encoding="utf-8").strip() + "\n"
    if (template.count(DIMENSION_PLACEHOLDER) != 3
        or template.count(FUNCTION_PLACEHOLDER) != 1
        or template.count(DIGEST_PLACEHOLDER) != 2):
        raise MigrationInputError("migration template contract drift")
    # Digest of exact approved input files and explicitly supplied dimension.
    source_hash = hashlib.sha256(
        (template + "\0" + guard + "\0" + dimension).encode("utf-8")
    ).hexdigest()
    sql = template.replace(FUNCTION_PLACEHOLDER, guard)
    sql = sql.replace(DIMENSION_PLACEHOLDER, dimension)
    sql = sql.replace(DIGEST_PLACEHOLDER, source_hash)
    if "__EMBEDDING_" in sql or "__MIGRATION_" in sql or "__RUN_FINALIZATION_" in sql:
        raise MigrationInputError("unreplaced migration placeholder")
    return sql


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render SQL; never connect/apply")
    parser.add_argument("--embedding-dimension", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = render(args.embedding_dimension)
    except MigrationInputError:
        print("ARBW_MIGRATION_CONFIG_INVALID", file=sys.stderr)
        return 2
    args.output.write_text(result, encoding="utf-8")
    print("ARBW_MIGRATION_RENDERED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
