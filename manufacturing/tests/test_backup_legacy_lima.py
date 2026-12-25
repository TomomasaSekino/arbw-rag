"""Static safety contract for legacy Lima DB inventory and optional dump."""
from pathlib import Path
import re
import subprocess

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backup_legacy_lima.sh"
TEXT = SCRIPT.read_text(encoding="utf-8")


def test_script_is_valid_bash() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_script_never_changes_a_vm_container_or_database() -> None:
    forbidden = [
        r"limactl\S*\s+(start|stop|delete|rm|edit|factory-reset)",
        r"docker\s+(stop|start|restart|rm|kill|volume\s+rm|compose)",
        r"n8n\s+import:",
        r"update:workflow",
        r"--decrypted",
        r"\b(DROP|TRUNCATE|DELETE\s+FROM|UPDATE\s+\w|INSERT\s+INTO|ALTER)\b",
        r"\bsudo\b",
    ]
    for pattern in forbidden:
        assert not re.search(pattern, TEXT), pattern


def test_inventory_defaults_to_read_only_no_export() -> None:
    assert "MODE=inventory" in TEXT
    assert '[[ "$MODE" == archive ]]' in TEXT
    assert "BEGIN READ ONLY;" in TEXT
    assert 'chmod 700 "$DEST_ROOT"' in TEXT
    assert "umask 077" in TEXT
    assert "export:credentials" not in TEXT
    assert "export:workflow" not in TEXT
    assert "--no-role-passwords" in TEXT


def test_archive_dump_is_explicit_and_does_not_consume_database_list() -> None:
    part = TEXT[TEXT.index("while IFS= read -r db; do") : TEXT.index('done <"$DEST/databases.txt"')]
    assert '[[ "$MODE" == archive ]]' in part
    for line in part.replace("\\\n", " ").splitlines():
        if line.strip().startswith("guest "):
            assert "</dev/null" in line or "<<'SQL'" in line, line


def test_vm_check_accepts_json_and_never_starts_vm() -> None:
    assert "json.loads(raw)" in TEXT
    assert "vm.get(\"status\"" in TEXT
    assert "ARBW_BACKUP_REFUSED_VM_NOT_RUNNING" in TEXT
    assert 'for container in arbw-db; do' in TEXT
    assert 'stat -f' in TEXT
