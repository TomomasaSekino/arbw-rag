from pathlib import Path
import importlib.util
import subprocess

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "verify_lock", REPOSITORY_ROOT / "poc" / "scripts" / "verify_lock.py"
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
parse_freeze = MODULE.parse_freeze
parse_lock = MODULE.parse_lock
validate_lock = MODULE.validate_lock
validate_installed = MODULE.validate_installed


def test_repository_lock_covers_runtime_test_and_build_roots() -> None:
    locked = validate_lock(
        REPOSITORY_ROOT / "poc" / "requirements.lock",
        REPOSITORY_ROOT / "pyproject.toml",
    )
    assert locked["hatchling"] == "1.27.0"
    assert locked["pip"] == "26.2.1"
    assert locked["pytest"] == "8.4.2"


def test_lock_rejects_unpinned_and_duplicate_entries(tmp_path: Path) -> None:
    unpinned = tmp_path / "unpinned.lock"
    unpinned.write_text("demo>=1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="exact"):
        parse_lock(unpinned)
    duplicate = tmp_path / "duplicate.lock"
    duplicate.write_text("demo==1\nDemo==1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        parse_lock(duplicate)
    option = tmp_path / "option.lock"
    option.write_text("--constraint other.txt\ndemo==1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported option"):
        parse_lock(option)


def test_freeze_parser_rejects_non_pinned_distribution() -> None:
    editable = "# Editable Git install with no remote (arbw-poc==0.1.0)\n-e /source\n"
    assert parse_freeze("demo==1\n" + editable) == {"demo": "1"}
    assert parse_freeze(
        "-e git+https://github.com/example/ARBW@abc123#egg=arbw_poc\n"
    ) == {}
    assert parse_freeze("arbw-poc @ file:///opt/arbw-poc\n") == {}
    with pytest.raises(ValueError, match="non-pinned"):
        parse_freeze("demo @ file:///tmp/demo\n")
    with pytest.raises(ValueError, match="unapproved editable"):
        parse_freeze("# Editable Git install with no remote (other==1.0)\n-e /other\n")
    with pytest.raises(ValueError, match="unapproved editable"):
        parse_freeze("-e git+https://github.com/example/other@abc123#egg=other\n")


def test_installed_comparison_rejects_lock_external_package(monkeypatch) -> None:
    monkeypatch.setattr(
        MODULE.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=[], returncode=0, stdout="demo==1\nunlocked==2\n", stderr=""
        ),
    )
    with pytest.raises(ValueError, match=r"extra=\['unlocked'\]"):
        validate_installed({"demo": "1"})
