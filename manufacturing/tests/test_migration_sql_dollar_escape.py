"""n8n Postgres v2.5 の String.replace によるSQL内のドル記号欠落を防ぐ契約テスト。

実DBには接続せず、rendererが生成するSQLとデプロイ時に埋め込むCodeノードを検証する。
"""
import importlib.util
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "manufacturing/deploy/deploy_arbw_n8n.py"
MIGRATE = ROOT / "manufacturing/n8n/arbw/wf_arbw.json"


def load_deploy():
    spec = importlib.util.spec_from_file_location("arbw_migration_escaping", DEPLOY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def js_replace_string(template, marker, replacement):
    """JS String.replace の置換文字列における $$ / $' / $` / $& をPythonで再現。"""
    assert template.count(marker) == 1
    prefix, suffix = template.split(marker)

    def expand(match):
        token = match.group()
        if token == "$$":
            return "$"
        if token == "$'":
            return suffix
        if token == "$`":
            return prefix
        if token == "$&":
            return marker
        raise AssertionError(token)

    return prefix + re.sub(r"\$(?:\$|'|`|&)", expand, replacement) + suffix


def test_three_postgres_nodes_use_escaped_fields():
    workflow = json.loads(MIGRATE.read_text(encoding="utf-8"))
    nodes = {n["name"]: n for n in workflow["nodes"]}
    assert nodes["Check migration applied"]["parameters"]["query"] == (
        "={{ $json['check_sql_for_postgres'] }}"
    )
    assert nodes["Apply migration"]["parameters"]["query"] == (
        "={{ $json.applied ? 'SELECT true AS applied;' : "
        "$('Migration loop').item.json.sql_for_postgres }}"
    )
    assert nodes["Register embedding condition"]["parameters"]["query"] == (
        "={{ $('Load reviewed migrations').first(0).json.condition_sql_for_postgres }}"
    )
    code = nodes["Load reviewed migrations"]["parameters"]["jsCode"]
    for original, escaped in (
        ("sql", "sql_for_postgres"),
        ("check_sql", "check_sql_for_postgres"),
        ("condition_sql", "condition_sql_for_postgres"),
    ):
        assert f"{escaped}:m.{original}.split('$').join('$$')" in code
    assert "replaceAll(" not in code


def test_all_rendered_sql_survives_js_replacement_without_modifying_originals():
    deploy = load_deploy()
    source = json.loads(MIGRATE.read_text(encoding="utf-8"))
    credentials = [
        {"type": "postgres", "name": "ARBW / Postgres Migrator", "id": "pg_migrator"},
        {"type": "postgres", "name": "ARBW / Postgres", "id": "pg_sync"},
        {"type": "postgres", "name": "ARBW / Postgres Search", "id": "pg_search"},
        {"type": "httpHeaderAuth", "name": "ARBW / Voyage", "id": "voyage"},
        {"type": "httpHeaderAuth", "name": "ARBW / Search Caller", "id": "caller"},
        {"type": "googleApi", "name": "Google / Sheets", "id": "sheets"},
        {"type": "googlePalmApi", "name": "Gemini API", "id": "gemini"},
    ]
    prepared = deploy.prepare_single(source, credentials, {"id": "hook", "name": "ARBW / Run Webhook"})
    code = next(n["parameters"]["jsCode"] for n in prepared["nodes"]
                if n["name"] == "Load reviewed migrations")
    script = """
const fs = require('node:fs');
const code = fs.readFileSync(0, 'utf8');
const items = new Function('$execution', code)({id: 12345});
process.stdout.write(JSON.stringify(items.map(x => x.json)));
"""
    output = subprocess.run(["node", "-e", script], input=code, text=True,
                            capture_output=True, timeout=30, check=False)
    assert output.returncode == 0, output.stderr
    items = json.loads(output.stdout)
    originals = deploy.migration_payload()
    condition = deploy.embedding_condition_sql()
    assert len(originals) == len(items) == 17
    assert items[0]["id"] == "0001_initial_schema"
    assert items[-4]["id"] == "0014_tx06_condition_lock"
    assert items[-3]["id"] == "0015_article_keyword"
    assert items[-2]["id"] == "0016_article_api"
    assert items[-1]["id"] == "0017_single_workflow"

    marker = "{{ query }}"
    template = "BEFORE " + marker + " AFTER"
    for actual, original in zip(items, originals):
        assert actual["id"] == original["id"]
        for key, raw in (
            ("sql", original["sql"]),
            ("check_sql", original["check_sql"]),
            ("condition_sql", condition),
        ):
            escaped = actual[key + "_for_postgres"]
            assert actual[key] == raw  # renderer生成内容・sha256計算対象を維持
            assert escaped == raw.replace("$", "$$")
            assert js_replace_string(template, marker, escaped) == (
                "BEFORE " + raw + " AFTER"
            )
    assert "^[1-9][0-9]*$'" in originals[2]["sql"]
    assert "$arbw_condition$" in condition


def test_javascript_replacement_special_tokens():
    marker = "{{ SQL }}"
    template = "prefix " + marker + " suffix"
    original = "A$'B$`C$&D$$E"
    escaped = original.replace("$", "$$")
    assert js_replace_string(template, marker, escaped) == (
        "prefix " + original + " suffix"
    )
    assert js_replace_string(template, marker, original) != (
        "prefix " + original + " suffix"
    )
