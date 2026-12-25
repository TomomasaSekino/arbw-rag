#!/usr/bin/env python3
import argparse
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


PIN_PATTERN = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;]+)$")
EDITABLE_COMMENT_PATTERN = re.compile(r"^# Editable .*\(([A-Za-z0-9_.-]+)==[^)]+\)$")
EDITABLE_EGG_PATTERN = re.compile(r"(?:[#&])egg=([A-Za-z0-9_.-]+)(?:&|$)")
ALLOWED_UNLISTED_DISTRIBUTIONS = {"arbw-poc"}
ALLOWED_LOCK_OPTION = re.compile(r"^--extra-index-url\s+https://[^\s]+$")


def parse_lock(path: Path) -> dict[str, str]:
    locked: dict[str, str] = {}
    for number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("--"):
            if ALLOWED_LOCK_OPTION.fullmatch(line) is None:
                raise ValueError(f"lock line {number} contains an unsupported option")
            continue
        match = PIN_PATTERN.fullmatch(line)
        if match is None:
            raise ValueError(f"lock line {number} is not an exact name==version pin")
        name = canonicalize_name(match.group(1))
        if name in locked:
            raise ValueError(f"duplicate lock package: {name}")
        locked[name] = match.group(2)
    if not locked:
        raise ValueError("lock is empty")
    return locked


def pyproject_requirements(path: Path) -> list[Requirement]:
    project = tomllib.loads(path.read_text(encoding="utf-8"))
    requirements = list(project["build-system"]["requires"])
    requirements.extend(project["project"].get("dependencies", []))
    for group in project["project"].get("optional-dependencies", {}).values():
        requirements.extend(group)
    return [Requirement(value) for value in requirements]


def validate_lock(lock_path: Path, pyproject_path: Path) -> dict[str, str]:
    locked = parse_lock(lock_path)
    requirements = pyproject_requirements(pyproject_path)
    roots = {canonicalize_name(requirement.name) for requirement in requirements}
    missing = sorted(roots - locked.keys())
    if missing:
        raise ValueError(f"pyproject dependencies missing from lock: {', '.join(missing)}")
    incompatible = sorted(
        canonicalize_name(requirement.name)
        for requirement in requirements
        if requirement.specifier
        and not requirement.specifier.contains(
            locked[canonicalize_name(requirement.name)], prereleases=True
        )
    )
    if incompatible:
        raise ValueError(f"lock versions violate pyproject constraints: {', '.join(incompatible)}")
    return locked


def parse_freeze(text: str) -> dict[str, str]:
    installed: dict[str, str] = {}
    pending_editable: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        editable_match = EDITABLE_COMMENT_PATTERN.fullmatch(line)
        if editable_match:
            pending_editable = canonicalize_name(editable_match.group(1))
            continue
        if line.startswith("#"):
            continue
        if line.startswith("-e "):
            egg_match = EDITABLE_EGG_PATTERN.search(line)
            editable_name = (
                canonicalize_name(egg_match.group(1)) if egg_match else pending_editable
            )
            if (
                pending_editable is not None
                and editable_name is not None
                and pending_editable != editable_name
            ):
                raise ValueError(f"pip freeze returned inconsistent editable metadata: {line}")
            if editable_name not in ALLOWED_UNLISTED_DISTRIBUTIONS:
                raise ValueError(f"pip freeze returned an unapproved editable distribution: {line}")
            pending_editable = None
            continue
        if " @ " in line:
            name = canonicalize_name(line.split(" @ ", 1)[0])
            if name in ALLOWED_UNLISTED_DISTRIBUTIONS:
                continue
            raise ValueError(f"pip freeze returned a non-pinned distribution: {line}")
        match = PIN_PATTERN.fullmatch(line)
        if match is None:
            raise ValueError(f"pip freeze returned a non-pinned distribution: {line}")
        installed[canonicalize_name(match.group(1))] = match.group(2)
        pending_editable = None
    return installed


def validate_installed(locked: dict[str, str]) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "pip", "freeze", "--all"],
        check=True,
        capture_output=True,
        text=True,
    )
    installed = parse_freeze(completed.stdout)
    missing = sorted(locked.keys() - installed.keys())
    extra = sorted(installed.keys() - locked.keys() - ALLOWED_UNLISTED_DISTRIBUTIONS)
    mismatched = sorted(
        name for name in locked.keys() & installed.keys() if locked[name] != installed[name]
    )
    if missing or extra or mismatched:
        raise ValueError(
            f"lock mismatch: missing={missing}, extra={extra}, version_mismatch={mismatched}"
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--pyproject", type=Path, required=True)
    parser.add_argument("--installed", action="store_true")
    args = parser.parse_args()
    try:
        locked = validate_lock(args.lock, args.pyproject)
        if args.installed:
            validate_installed(locked)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"lock verification failed: {exc}", file=sys.stderr)
        return 1
    mode = "lock and installed environment" if args.installed else "lock structure"
    print(f"verified {mode}: {len(locked)} pinned distributions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
