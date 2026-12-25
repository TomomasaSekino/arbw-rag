from pathlib import Path
import importlib.util

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures" / "limactl"
SPEC = importlib.util.spec_from_file_location(
    "collect_luna_host", REPOSITORY_ROOT / "poc" / "scripts" / "collect_luna_host.py"
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_vm_stat_calculates_available_memory() -> None:
    text = "Mach Virtual Memory Statistics: (page size of 4096 bytes)\n"
    text += "Pages free: 10.\nPages inactive: 20.\nPages speculative: 5.\n"
    page_size, available = MODULE.parse_vm_stat(text)
    assert page_size == 4096
    assert available == 35 * 4096


def test_lima_220_normal_fixture_returns_measured_values() -> None:
    inventory = MODULE.parse_lima_inventory(fixture("normal.jsonl"))
    assert inventory["arbw-poc"]["cpus"] == 2
    assert inventory["arbw-poc"]["memory"] == 4_294_967_296
    assert inventory["arbw-poc"]["disk"] == 42_949_672_960
    assert inventory["arbw-poc"]["status"] == "Running"
    comparison = MODULE.compare_poc_baseline(fixture("baseline.jsonl"), inventory)
    assert comparison["unchanged"] is True
    assert comparison["baseline_sha256"] == comparison["current_sha256"]


def test_lima_resource_mismatch_fixture_is_rejected() -> None:
    with pytest.raises(ValueError, match="2 vCPU"):
        MODULE.parse_lima_inventory(fixture("resource-mismatch.jsonl"))


def test_lima_stopped_baseline_is_accepted_for_initial_and_final_checks() -> None:
    inventory = MODULE.parse_lima_inventory(fixture("baseline.jsonl"), "Stopped")
    assert inventory["arbw-poc"]["status"] == "Stopped"


def test_lima_state_mismatch_fixture_is_rejected() -> None:
    with pytest.raises(ValueError, match="ASFNPS poc must be Running"):
        MODULE.parse_lima_inventory(fixture("state-mismatch.jsonl"))


def test_lima_missing_target_fixture_is_rejected() -> None:
    with pytest.raises(ValueError, match="required Lima VM missing: arbw-poc"):
        MODULE.parse_lima_inventory(fixture("target-missing.jsonl"))


def test_lima_reader_invokes_fixed_instances_without_claimed_resources(monkeypatch) -> None:
    calls = []

    def fake_command(*args: str) -> str:
        calls.append(args)
        return fixture("normal.jsonl")

    monkeypatch.setattr(MODULE, "command", fake_command)
    MODULE.read_lima_inventory()
    assert calls == [
        (MODULE.LIMACTL, "list", "aixiac", "poc", "arbw-poc", "--format=json")
    ]


def test_asfnps_poc_change_from_baseline_is_rejected() -> None:
    current = MODULE.parse_lima_inventory(fixture("normal.jsonl"))
    current["poc"]["hostAgentPID"] = 999
    with pytest.raises(ValueError, match="changed from the pre-operation baseline"):
        MODULE.compare_poc_baseline(fixture("baseline.jsonl"), current)
