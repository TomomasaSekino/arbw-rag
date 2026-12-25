#!/usr/bin/env python3
"""macOS-only, read-only ARBW migration inventory. No sudo or secret access."""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys

SERVICE = "/Library/LaunchDaemons/com.shaman.n8n.plist"
COMMANDS = {
    "user": ["id", "-un"],
    "macos": ["sw_vers", "-productVersion"],
    "architecture": ["uname", "-m"],
    "node": ["node", "--version"],
    "n8n": ["n8n", "--version"],
    "postgres_cli": ["psql", "--version"],
    "postgres_config": ["pg_config", "--version"],
    "macports": ["port", "version"],
    "ollama": ["ollama", "--version"],
}

def command_state(argv):
    if not shutil.which(argv[0]):
        return {"status": "not_in_path"}
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=6, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "unavailable"}
    if p.returncode:
        return {"status": "error", "return_code": p.returncode}
    # Only version strings and non-secret command results are emitted.
    value = (p.stdout or p.stderr).strip()
    if argv[0] == "id":
        return {"status": "ok", "is_expected_user": value == "luna-user"}
    if argv[0] == "port" or argv[0] == "ollama":
        return {"status": "ok", "installed": True}
    if not re.fullmatch(r"[a-zA-Z0-9._() /,+-]{1,100}", value):
        return {"status": "ok", "value": "redacted"}
    return {"status": "ok", "value": value}

def port_state(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return "reachable"
    except OSError:
        return "not_reachable"

def listening_ports():
    """Inspect system-wide TCP listeners using BSD netstat, not per-user lsof."""
    if not shutil.which("netstat"):
        return {"status": "not_in_path", "ports": []}
    try:
        p = subprocess.run(
            ["netstat", "-anv", "-p", "tcp"],
            capture_output=True, text=True, timeout=8, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "unverified", "ports": []}
    if p.returncode:
        return {"status": "unverified", "ports": []}

    ports = set()
    header_found = False
    unparsed_listeners = 0
    for line in p.stdout.splitlines():
        fields = line.split()
        if fields and fields[0] == "Proto":
            header_found = True
        if "LISTEN" not in fields:
            continue
        # Includes macOS tcp46 (dual-stack) and any future tcp* variant.
        # Unknown protocol labels or malformed LISTEN lines must fail closed.
        if not fields[0].startswith("tcp") or len(fields) < 6:
            unparsed_listeners += 1
            continue
        # BSD netstat: proto recv-q send-q local-address foreign-address state
        # local-address: *.5432, 127.0.0.1.5432, 10.0.0.8.5432,
        #                 ::1.5432 or fe80::1%lo0.5432
        address, separator, port_text = fields[3].rpartition(".")
        if separator and address and port_text.isascii() and port_text.isdecimal():
            port = int(port_text)
            if 1 <= port <= 65535:
                ports.add(port)
                continue
        unparsed_listeners += 1

    # Unrecognized formats are not evidence that a port is free.
    return {
        "status": "ok" if header_found and not unparsed_listeners else "unverified",
        "ports": sorted(ports),
        "unparsed_listeners": unparsed_listeners,
    }

def n8n_launchd():
    """Query the system launchd domain, never the per-user launchctl list."""
    if not shutil.which("launchctl"):
        return {"status": "not_in_path", "registration": "unverified"}
    try:
        p = subprocess.run(
            ["launchctl", "print", "system/com.shaman.n8n"],
            capture_output=True, text=True, timeout=8, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "unverified", "registration": "unverified"}
    if p.returncode:
        # Could be permission denied or absent: do not report "not registered".
        return {"status": "unverified", "registration": "unverified"}
    return {"status": "ok", "registration": "registered"}

def inventory(db_port):
    listeners = listening_ports()
    return {
        "result": "read_only",
        "changes": 0,
        "checks": {key: command_state(cmd) for key, cmd in COMMANDS.items()},
        "service_plist_exists": os.path.isfile(SERVICE),
        "launchd": n8n_launchd(),
        "listening_tcp": listeners,
        "port_5678": port_state(5678),
        "candidate_db_port": {
            "port": db_port,
            "loopback_state": port_state(db_port),
            "listener_observed": db_port in listeners["ports"],
            "status": "possible_conflict" if db_port in listeners["ports"] else "unverified",
        },
        "warnings": [
            "A listener not observed by netstat is not proof that a port is free.",
            "LaunchDaemon state is unverified if an unprivileged system-domain query fails.",
            "No database credentials, schema, models or service ownership verified.",
            "OS privilege, native pgvector and Embedding compatibility remain open gates."
        ],
    }

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-port", type=int, default=5432)
    args = parser.parse_args(argv)
    if not 1 <= args.db_port <= 65535:
        parser.error("--db-port must be 1..65535")
    if sys.platform != "darwin":
        print(json.dumps({"result": "not_macos", "changes": 0}))
        return 2
    print(json.dumps(inventory(args.db_port), ensure_ascii=False, sort_keys=True))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
