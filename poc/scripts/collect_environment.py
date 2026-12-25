#!/usr/bin/env python3
import argparse
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import platform
import shlex
import sys
import uuid

from arbw_poc.generation import FIXED_DIMENSIONS, FIXED_MODEL_ID
from arbw_poc.config import get_settings
import psycopg


def package_version(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target-git-commit", required=True)
    parser.add_argument("--config-id", required=True)
    parser.add_argument("--host-snapshot", type=Path, required=True)
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    host_snapshot = json.loads(args.host_snapshot.read_text(encoding="utf-8"))
    vm_state = host_snapshot["vm_state"]
    settings = get_settings()
    with psycopg.connect(settings.database_dsn) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('server_version')")
        postgresql_version = cursor.fetchone()[0]
        cursor.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        vector_row = cursor.fetchone()
    if vector_row is None:
        raise RuntimeError("pgvector extension is not installed")
    guest_os = platform.freedesktop_os_release().get("PRETTY_NAME", platform.platform())
    lima_vm = dict(host_snapshot["lima_vm"])
    lima_vm["guest_os"] = guest_os
    evidence = {
        "evidence_type": "environment",
        "run_id": args.run_id or str(uuid.uuid4()),
        "target_git_commit": args.target_git_commit,
        "config_id": args.config_id,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "execution_command": shlex.join(sys.argv),
        "exit_code": 0,
        "vm_state": vm_state,
        "lima_version": host_snapshot["lima_version"],
        "asfnps_poc_comparison": host_snapshot["asfnps_poc_comparison"],
        "luna_host_os": host_snapshot["luna_host_os"],
        "host_measurement_captured_at": host_snapshot["captured_at"],
        "host_resources": host_snapshot["host_resources"],
        "lima_vm": lima_vm,
        "python": {"version": platform.python_version()},
        "postgresql": {"version": postgresql_version},
        "pgvector": {"version": vector_row[0]},
        "model": {
            "model_id": FIXED_MODEL_ID,
            "model_revision": settings.embedding_model_digest,
            "dimensions": FIXED_DIMENSIONS,
        },
        "python_packages": {
            "httpx": package_version("httpx"),
            "psycopg": package_version("psycopg"),
            "pgvector": package_version("pgvector"),
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": "ok", "run_id": evidence["run_id"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
