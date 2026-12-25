#!/usr/bin/env python3
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess


LIMACTL = "/opt/local/bin/limactl"
LIMA_VERSION = "2.2.0"
INSTANCE_NAMES = ("aixiac", "poc", "arbw-poc")
EXPECTED_ARBW = {
    "name": "arbw-poc",
    "status": "Running",
    "cpus": 2,
    "memory": 4_294_967_296,
    "disk": 42_949_672_960,
}


def command(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def parse_vm_stat(text: str) -> tuple[int, int]:
    page_size_match = re.search(r"page size of (\d+) bytes", text)
    if page_size_match is None:
        raise ValueError("vm_stat page size is missing")
    page_size = int(page_size_match.group(1))
    pages: dict[str, int] = {}
    for line in text.splitlines()[1:]:
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        digits = value.strip().rstrip(".")
        if digits.isdigit():
            pages[name] = int(digits)
    available_pages = sum(
        pages.get(name, 0)
        for name in ("Pages free", "Pages inactive", "Pages speculative")
    )
    return page_size, available_pages * page_size


def parse_lima_output(text: str) -> dict[str, dict]:
    """Parse Lima 2.2.0 `limactl list --format=json` NDJSON output."""
    instances: dict[str, dict] = {}
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"unsupported limactl JSON at line {line_number}") from exc
        if not isinstance(item, dict):
            raise ValueError(f"limactl item at line {line_number} is not an object")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"limactl item at line {line_number} has no name")
        if name in instances:
            raise ValueError(f"duplicate Lima VM: {name}")
        if item.get("limaVersion") != LIMA_VERSION:
            raise ValueError(f"unsupported Lima output/version for VM: {name}")
        if not isinstance(item.get("status"), str):
            raise ValueError(f"Lima VM status is missing: {name}")
        for field in ("cpus", "memory", "disk"):
            if not isinstance(item.get(field), int) or isinstance(item[field], bool):
                raise ValueError(f"Lima VM resource field is missing or invalid: {name}.{field}")
        instances[name] = item

    missing = sorted(set(INSTANCE_NAMES) - instances.keys())
    if missing:
        raise ValueError(f"required Lima VM missing: {', '.join(missing)}")
    return instances


def parse_lima_inventory(
    text: str, expected_arbw_status: str = "Running"
) -> dict[str, dict]:
    instances = parse_lima_output(text)
    if instances["aixiac"]["status"] != "Stopped":
        raise ValueError("aixiac must be Stopped")
    if instances["poc"]["status"] != "Running":
        raise ValueError("ASFNPS poc must be Running")

    arbw = instances["arbw-poc"]
    expected_arbw = {**EXPECTED_ARBW, "status": expected_arbw_status}
    actual_arbw = {field: arbw.get(field) for field in expected_arbw}
    if actual_arbw != expected_arbw:
        raise ValueError(
            f"arbw-poc must be {expected_arbw_status} with 2 vCPU, "
            "4 GiB memory, and 40 GiB disk"
        )
    return instances


def canonical_instance_sha256(instance: dict) -> str:
    canonical = json.dumps(instance, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(canonical).hexdigest()


def compare_poc_baseline(baseline_text: str, current: dict[str, dict]) -> dict[str, object]:
    baseline = parse_lima_output(baseline_text)
    if baseline["aixiac"]["status"] != "Stopped" or baseline["poc"]["status"] != "Running":
        raise ValueError("baseline must show aixiac Stopped and ASFNPS poc Running")
    baseline_sha = canonical_instance_sha256(baseline["poc"])
    current_sha = canonical_instance_sha256(current["poc"])
    if baseline_sha != current_sha:
        raise ValueError("ASFNPS poc changed from the pre-operation baseline")
    return {
        "unchanged": True,
        "baseline_sha256": baseline_sha,
        "current_sha256": current_sha,
    }


def read_lima_inventory() -> dict[str, dict]:
    output = command(LIMACTL, "list", *INSTANCE_NAMES, "--format=json")
    return parse_lima_inventory(output)


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--check-limactl-output", type=Path)
    parser.add_argument("--poc-baseline", type=Path, required=True)
    parser.add_argument(
        "--expected-arbw-status", choices=("Running", "Stopped"), default="Running"
    )
    args = parser.parse_args()
    baseline_text = args.poc_baseline.read_text(encoding="utf-8")

    if args.check_limactl_output is not None:
        instances = parse_lima_inventory(
            args.check_limactl_output.read_text(encoding="utf-8"),
            args.expected_arbw_status,
        )
        compare_poc_baseline(baseline_text, instances)
        print(
            json.dumps(
                {
                    "status": "supported",
                    "lima_version": LIMA_VERSION,
                    "instances": {name: instances[name]["status"] for name in INSTANCE_NAMES},
                }
            )
        )
        return 0

    if args.expected_arbw_status != "Running":
        raise ValueError("host snapshot collection requires arbw-poc Running")
    instances = read_lima_inventory()
    poc_comparison = compare_poc_baseline(baseline_text, instances)
    vm_stat = command("/usr/bin/vm_stat")
    _page_size, available_bytes = parse_vm_stat(vm_stat)
    load_1m, load_5m, load_15m = os.getloadavg()
    cpu_usage = next(
        (
            line.strip()
            for line in command("/usr/bin/top", "-l", "1", "-n", "0").splitlines()
            if "CPU usage" in line
        ),
        "",
    )
    if not cpu_usage:
        raise ValueError("host CPU usage is missing")
    arbw = instances["arbw-poc"]
    snapshot = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "lima_version": LIMA_VERSION,
        "luna_host_os": {
            "product_name": command("/usr/bin/sw_vers", "-productName"),
            "product_version": command("/usr/bin/sw_vers", "-productVersion"),
            "build_version": command("/usr/bin/sw_vers", "-buildVersion"),
        },
        "host_resources": {
            "cpu": {
                "logical_count": int(command("/usr/sbin/sysctl", "-n", "hw.logicalcpu")),
                "usage": cpu_usage,
                "load_average_1m": load_1m,
                "load_average_5m": load_5m,
                "load_average_15m": load_15m,
            },
            "memory": {
                "total_bytes": int(command("/usr/sbin/sysctl", "-n", "hw.memsize")),
                "available_bytes": available_bytes,
            },
        },
        "lima_vm": {
            "name": arbw["name"],
            "vcpus": arbw["cpus"],
            "memory_bytes": arbw["memory"],
            "disk_bytes": arbw["disk"],
        },
        "asfnps_poc_comparison": poc_comparison,
        "vm_state": {
            "aixiac": instances["aixiac"]["status"].lower(),
            "arbw-poc": arbw["status"].lower(),
            "poc": "running_unchanged",
        },
    }
    assert args.output is not None
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": "ok", "captured_at": snapshot["captured_at"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
