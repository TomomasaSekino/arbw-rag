"""#154：統合版 ARBW の配備（値と Credential の埋め込み、検査、公開）。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from manufacturing.tests.test_issue113_actions_migration import load_deploy

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / "manufacturing/n8n/arbw/wf_arbw.json"
HOOK = {"id": "runHook", "name": "ARBW / Run Webhook"}
ENTRIES = [
    {"id": "pgMain", "name": "ARBW / Postgres", "type": "postgres"},
    {"id": "pgMig", "name": "ARBW / Postgres Migrator", "type": "postgres"},
    {"id": "pgSearch", "name": "ARBW / Postgres Search", "type": "postgres"},
    {"id": "pgOther", "name": "Other / Postgres", "type": "postgres"},
    {"id": "voyage", "name": "ARBW / Voyage", "type": "httpHeaderAuth"},
    {"id": "caller", "name": "ARBW / Search Caller", "type": "httpHeaderAuth"},
    {"id": "runHook", "name": "ARBW / Run Webhook", "type": "httpHeaderAuth"},
    {"id": "sheets", "name": "Google / Sheets", "type": "googleApi"},
    {"id": "gemini", "name": "Gemini API", "type": "googlePalmApi"},
]


def source():
    return json.loads(WORKFLOW.read_text(encoding="utf-8"))


def prepared():
    return load_deploy().prepare_single(source(), copy.deepcopy(ENTRIES), dict(HOOK))


def test_prepare_single_fills_every_marker_and_credential():
    deploy = load_deploy()
    entry = prepared()
    text = json.dumps(entry, ensure_ascii=False)
    assert "__ARBW_" not in text and "__ENV:" not in text
    assert set(entry) == {"name", "nodes", "connections", "settings"}
    nodes = {n["name"]: n for n in entry["nodes"]}
    for name, (_mode, path, response_mode) in deploy.SINGLE_WEBHOOKS.items():
        cred = nodes[name]["credentials"]["httpHeaderAuth"]
        expected = "caller" if response_mode == "responseNode" else "runHook"
        assert cred["id"] == expected, name
        assert nodes[name]["parameters"]["path"] == path
    roles = deploy.postgres_roles()
    ids = {"ARBW / Postgres": "pgMain", "ARBW / Postgres Migrator": "pgMig",
           "ARBW / Postgres Search": "pgSearch"}
    for name, role in roles.items():
        assert nodes[name]["credentials"]["postgres"] == {"id": ids[role], "name": role}
    for name in ("Embedding", "Query embedding"):
        assert nodes[name]["credentials"] == {"httpHeaderAuth": {"id": "voyage",
                                                                 "name": "ARBW / Voyage"}}
        assert nodes[name]["parameters"]["url"] == "https://ai.mongodb.com/v1/embeddings"
    assert nodes["Embedding"]["maxTries"] == deploy.SYNC_CONFIG["if03_max_tries"]
    assert nodes["Embedding"]["parameters"]["options"]["timeout"] == 120000
    assert nodes["Query embedding"]["parameters"]["options"]["timeout"] == 1500
    assert nodes["WP list"]["parameters"]["options"]["timeout"] == 30000
    assert nodes["Read SHAMAN queue"]["credentials"]["googleApi"]["id"] == "sheets"
    assert nodes["Gemini countTokens"]["credentials"]["googlePalmApi"]["id"] == "gemini"
    load = nodes["Load reviewed migrations"]["parameters"]["jsCode"]
    assert "0017_single_workflow" in load and "voyage-4-large" in load
    assert '"candidate_limit": 20' in nodes["Sync sites"]["parameters"]["jsCode"]


@pytest.mark.parametrize("change", ["extra_webhook", "no_auth", "path", "schedule"])
def test_prepare_single_rejects_unapproved_entry_points(change):
    deploy = load_deploy()
    data = source()
    nodes = {n["name"]: n for n in data["nodes"]}
    if change == "extra_webhook":
        extra = copy.deepcopy(nodes["Migrate Webhook"])
        extra["name"] = "Open Webhook"
        data["nodes"].append(extra)
    elif change == "no_auth":
        nodes["Search Webhook"]["parameters"]["authentication"] = "none"
    elif change == "path":
        nodes["Keyword Webhook"]["parameters"]["path"] = "other"
    else:
        nodes["Daily 01:00 JST"]["parameters"]["rule"]["interval"][0]["expression"] = "0 * * * *"
    with pytest.raises(RuntimeError):
        deploy.prepare_single(data, copy.deepcopy(ENTRIES), dict(HOOK))


def test_postgres_node_without_a_role_stops_the_deploy():
    deploy = load_deploy()
    data = source()
    extra = copy.deepcopy(next(n for n in data["nodes"] if n["name"] == "Save article"))
    extra["name"] = "Unreviewed query"
    data["nodes"].append(extra)
    with pytest.raises(RuntimeError, match="Postgres"):
        deploy.prepare_single(data, copy.deepcopy(ENTRIES), dict(HOOK))


def test_main_checks_then_changes_credentials_then_publishes():
    text = (ROOT / "manufacturing/deploy/deploy_arbw_n8n.py").read_text(encoding="utf-8")
    body = text[text.index("def main():"):]
    checks = body[:body.index("# 2. Credential")]
    for call in ("check_credentials(", "prepare_single(source, with_pending(entries), PENDING_HOOK)",
                 "check_target(client, existing)"):
        assert call in checks
    assert "unpublish" not in text and "DELETE" not in text


def test_actions_target_the_single_workflow():
    deploy = load_deploy()
    assert deploy.target("sync") == ("ARBW", "arbw-sync")
    assert deploy.target("keyword-worker") == ("ARBW", "arbw-keyword-worker")
    assert deploy.target("article-body") == ("ARBW", "v1/knowledge/articles/body")
    with pytest.raises(KeyError):
        deploy.target("search-check")


def test_migration_0017_runs_once_only_for_pr_161():
    source = (ROOT / ".github/workflows/deploy-arbw-n8n.yml").read_text(encoding="utf-8")
    assert source.count("github.event.pull_request.number == 161") == 2
    assert 'ARBW_POST_MERGE_PR: "161"' in source
    block = source[source.index("#154 統合版 0017"):]
    assert "--workflow migrate" in block and "--workflow sync" not in block


class FakeN8n:
    """Records every call. Any POST/PATCH/PUT/DELETE is a change."""

    def __init__(self, workflows, credentials=None):
        self.flows = {w["id"]: copy.deepcopy(w) for w in workflows}
        self.credentials = copy.deepcopy(credentials if credentials is not None else ENTRIES)
        self.listing = [{"id": w["id"], "name": w["name"]} for w in workflows]
        self.calls = []

    def all(self, resource):
        return copy.deepcopy(self.credentials if resource == "credentials" else self.listing)

    def request(self, method, path, body=None):
        self.calls.append((method, path))
        parts = path.split("?")[0].split("/")
        if method == "GET":
            return copy.deepcopy(self.flows[parts[2]])
        if method == "POST" and path == "/workflows":
            self.flows["new"] = {**body, "id": "new", "versionId": "v1", "active": False}
            return {"id": "new"}
        if method == "PUT":
            self.flows[parts[2]].update(body, versionId="v2")
        if method == "POST" and parts[-1] == "publish":
            self.flows[parts[2]].update(active=True, activeVersionId=body["versionId"])
        return {"id": "created"}

    def changes(self):
        return [c for c in self.calls if c[0] != "GET"]


def run_main(monkeypatch, client):
    deploy = load_deploy()
    monkeypatch.setattr(deploy, "verify_runner", lambda: None)
    monkeypatch.setattr(deploy, "N8n", lambda key: client)
    monkeypatch.setenv("N8N_DEPLOY_API_KEY", "fixture")
    monkeypatch.setenv("ARBW_RUN_WEBHOOK_TOKEN", "fixture")
    return deploy


SINGLE_LIVE = [{"id": "a1", "name": "ARBW", "active": True, "nodes": [], "connections": {},
                "settings": {}}]


@pytest.mark.parametrize("broken", ["webhook", "credential", "single_duplicate",
                                    "single_bad_id", "single_renamed"])
def test_failed_check_changes_nothing(monkeypatch, broken):
    """#161 review B1/B2: a failed check stops main() before any credential or workflow change."""
    flows = copy.deepcopy(SINGLE_LIVE)
    credentials = copy.deepcopy(ENTRIES)
    if broken == "credential":
        credentials.append({"id": "dup", "name": "ARBW / Run Webhook", "type": "httpHeaderAuth"})
    elif broken == "single_duplicate":
        flows.append({"id": "a2", "name": "ARBW"})
    elif broken == "single_bad_id":
        flows[0]["id"] = "bad id!"
    client = FakeN8n(flows, credentials)
    if broken == "single_renamed":
        client.flows["a1"]["name"] = "Someone else"
    deploy = run_main(monkeypatch, client)
    if broken == "webhook":
        monkeypatch.setitem(deploy.SINGLE_WEBHOOKS, "Search Webhook",
                            ("search", "v1/other", "responseNode"))
    with pytest.raises(RuntimeError):
        deploy.main()
    assert client.changes() == []


def test_valid_deploy_changes_credentials_then_publishes_the_single_workflow(monkeypatch):
    client = FakeN8n(copy.deepcopy(SINGLE_LIVE))
    deploy = run_main(monkeypatch, client)
    deploy.main()
    changes = client.changes()
    assert changes[0] == ("PATCH", "/credentials/runHook")
    assert ("PUT", "/workflows/a1?publishIfActive=false") in changes
    assert changes[-1] == ("POST", "/workflows/a1/publish")
    assert not any(c[1].endswith("/unpublish") or c[0] == "DELETE" for c in changes)
