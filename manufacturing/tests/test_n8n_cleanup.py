"""Cleanup contracts (#137 precedent, #154 deletion of the six): no live n8n or Actions calls."""
from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import sys

import pytest

from manufacturing.tests.test_issue113_actions_migration import load_deploy

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def load_cleanup():
    sys.path.insert(0, str(DEPLOY))
    try:
        spec = importlib.util.spec_from_file_location("arbw_cleanup_test", DEPLOY / "cleanup_arbw_n8n.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.pop(0)


def test_embedding_eval_is_unavailable_everywhere():
    deploy = load_deploy()
    assert {m for m, _p, _r in deploy.SINGLE_WEBHOOKS.values()} == {
        "sync", "migrate", "search", "article-list", "article-body", "keyword-worker"}
    assert set(deploy.EMBEDDING_ENDPOINTS) == {"voyage"}
    sys.path.insert(0, str(DEPLOY))
    try:
        import run_arbw_workflow as runner
        import parse_arbw_comment as parser
        assert "embedding-eval" not in runner.RUNNABLE_WORKFLOWS
        assert "embedding-eval" not in runner.TIMEOUTS
        assert parser.parse_command("/arbw-run embedding-eval") is None
    finally:
        sys.path.pop(0)
    assert not (DEPLOY.parent / "n8n/wf_embedding_model_comparison_manual.json").exists()
    actions = (DEPLOY.parents[1] / ".github/workflows/run-arbw-n8n.yml").read_text()
    assert "embedding-eval" not in actions


class CleanupClient:
    """In-memory n8n. Any call other than GET is a change."""

    def __init__(self, flows, fail_delete=None):
        self.flows = copy.deepcopy(flows)
        self.fail_delete = fail_delete
        self.unfinished = {}        # workflow ID -> status of one unfinished execution
        self.broken_executions = set()
        self.calls = []

    def all(self, name):
        assert name == "workflows"
        return [{"id": w["id"], "name": w["name"]} for w in self.flows.values()]

    def request(self, method, path, body=None):
        self.calls.append((method, path))
        if path.startswith("/executions?"):
            assert method == "GET"
            query = dict(x.split("=", 1) for x in path.split("?", 1)[1].split("&"))
            if query["workflowId"] in self.broken_executions:
                raise RuntimeError("n8n API GET /executions HTTP 500")
            hit = self.unfinished.get(query["workflowId"]) == query["status"]
            return {"data": [{"id": "e1"}] if hit else []}
        wid = path.split("/")[2]
        if method == "GET":
            return copy.deepcopy(self.flows[wid])
        if method == "DELETE":
            if wid == self.fail_delete:
                raise RuntimeError("DELETE_FAILED")
            del self.flows[wid]
            return {}
        raise AssertionError((method, path))

    def changes(self):
        return [c for c in self.calls if c[0] != "GET"]


def fixtures():
    flows = {wid: {"id": wid, "name": name, "active": False,
                   "nodes": [{"name": "n-" + wid}], "connections": {}, "settings": {},
                   "versionId": "v1"}
             for wid, name in load_cleanup().RETIRED}
    flows["single"] = {"id": "single", "name": "ARBW", "active": True,
                       "nodes": [], "connections": {}, "settings": {}}
    flows["other"] = {"id": "other", "name": "ARBW | something else", "active": False,
                      "nodes": [], "connections": {}, "settings": {}}
    flows["nonarbw"] = {"id": "nonarbw", "name": "SHAMAN | Keep",
                        "active": True, "nodes": [], "connections": {}, "settings": {}}
    return flows


IDS = [wid for wid, _name in load_cleanup().RETIRED]


def test_retired_pairs_are_the_six_ids_and_names_from_the_161_deploy_log():
    assert load_cleanup().RETIRED == (
        ("cDxgaCR7GiiNhLzY", "ARBW | Multi-site public REST sync"),
        ("3XLzIe49wllZ7vu9", "ARBW | Apply migrations"),
        ("Rpj9z0zHrRob51As", "ARBW | Knowledge search"),
        ("8F8VCP7JvydA0OYD", "ARBW | Article list"),
        ("5ahInZLd9pbpqJRH", "ARBW | Article body"),
        ("bMGd1qk8MvmGLLke", "ARBW | Keyword worker"))


def run_both(tmp_path, client):
    cleanup = load_cleanup()
    cleanup.backup(client, tmp_path / "backup")
    return cleanup.delete(client, "123", tmp_path / "backup", tmp_path / "result")


def test_backup_then_delete_removes_only_the_six(tmp_path):
    c = CleanupClient(fixtures())
    cleanup = load_cleanup()
    manifest = cleanup.backup(c, tmp_path / "backup")
    assert c.changes() == []                       # the backup phase never deletes
    assert [t["id"] for t in manifest["targets"]] == IDS
    for t in manifest["targets"]:
        saved = json.loads((tmp_path / "backup" / (t["id"] + ".json")).read_text())
        assert saved["nodes"] == [{"name": "n-" + t["id"]}] and saved["id"] == t["id"]
    result = cleanup.delete(c, "123", tmp_path / "backup", tmp_path / "result")
    assert result["status"] == "success" and result["remaining"] == []
    assert [d["id"] for d in result["deleted"]] == IDS
    assert result["after"] == {"retired_ids_left": [], "single_published": True}
    assert set(c.flows) == {"single", "other", "nonarbw"}
    assert c.changes() == [("DELETE", "/workflows/" + wid) for wid in IDS]
    saved = json.loads((tmp_path / "result" / "manifest.json").read_text())
    assert saved["status"] == "success" and saved["backup_artifact_id"] == "123"


def broken(case):
    flows = fixtures()
    first, second = IDS[0], IDS[1]
    if case == "missing":
        del flows[IDS[2]]
    elif case == "same_name_other_id":
        flows["impostor"] = {**flows.pop(first), "id": "impostor"}
    elif case == "duplicate_name":
        flows["dup"] = {**flows[second], "id": "dup"}
    elif case == "duplicate_id":
        flows["x"] = {**flows[second], "name": "ARBW | renamed copy"}
        flows["x"]["id"] = second
    elif case == "still_published":
        flows[IDS[5]]["active"] = True
    elif case == "single_missing":
        del flows["single"]
    elif case == "single_unpublished":
        flows["single"]["active"] = False
    return flows


CHECK_FAILURES = ["missing", "same_name_other_id", "duplicate_name", "duplicate_id",
                  "still_published", "single_missing", "single_unpublished", "renamed",
                  "running", "waiting", "new", "executions_api_error"]


def prepare_failure(case):
    c = CleanupClient(broken(case))
    if case == "renamed":
        c.flows[IDS[5]]["name"] = "renamed meanwhile"   # the last of the six to be read
    elif case in ("running", "waiting", "new"):
        c.unfinished[IDS[3]] = case
    elif case == "executions_api_error":
        c.broken_executions.add(IDS[4])
    return c


@pytest.mark.parametrize("case", CHECK_FAILURES)
def test_any_failed_check_in_the_backup_phase_changes_nothing(tmp_path, case):
    c = prepare_failure(case)
    with pytest.raises(RuntimeError):
        load_cleanup().backup(c, tmp_path / "backup")
    assert c.changes() == []
    assert not (tmp_path / "backup" / "manifest.json").exists()


@pytest.mark.parametrize("case", CHECK_FAILURES)
def test_any_failed_check_in_the_delete_phase_deletes_nothing(tmp_path, case):
    """The state changes between the backup (already uploaded) and the delete phase."""
    c = CleanupClient(fixtures())
    load_cleanup().backup(c, tmp_path / "backup")
    later = prepare_failure(case)
    with pytest.raises(RuntimeError):
        load_cleanup().delete(later, "123", tmp_path / "backup", tmp_path / "result")
    assert later.changes() == []
    assert json.loads((tmp_path / "result" / "manifest.json").read_text())["status"] == "failure"


@pytest.mark.parametrize("case", ["no_artifact_id", "manifest_missing", "file_missing",
                                  "file_edited", "manifest_other_pair", "content_changed"])
def test_a_backup_problem_deletes_nothing(tmp_path, case):
    c = CleanupClient(fixtures())
    cleanup = load_cleanup()
    cleanup.backup(c, tmp_path / "backup")
    artifact = "123"
    folder = tmp_path / "backup"
    if case == "no_artifact_id":
        artifact = ""
    elif case == "manifest_missing":
        (folder / "manifest.json").unlink()
    elif case == "file_missing":
        (folder / (IDS[2] + ".json")).unlink()
    elif case == "file_edited":
        path = folder / (IDS[2] + ".json")
        path.write_text(path.read_text().replace("n-", "x-"))
    elif case == "manifest_other_pair":
        manifest = json.loads((folder / "manifest.json").read_text())
        manifest["targets"][0]["id"] = "other"
        (folder / "manifest.json").write_text(json.dumps(manifest))
    else:
        c.flows[IDS[1]]["nodes"] = [{"name": "edited after the backup"}]
    with pytest.raises((RuntimeError, OSError)):
        cleanup.delete(c, artifact, folder, tmp_path / "result")
    assert c.changes() == []


def test_a_change_just_before_one_delete_stops_there(tmp_path):
    """Each workflow is read again right before its own DELETE."""
    c = CleanupClient(fixtures())
    cleanup = load_cleanup()
    cleanup.backup(c, tmp_path / "backup")
    original = c.request

    def request(method, path, body=None):
        if method == "DELETE" and path.endswith(IDS[1]):
            c.unfinished[IDS[2]] = "running"           # someone ran the third one meanwhile
        return original(method, path, body)

    c.request = request
    with pytest.raises(RuntimeError, match="UNFINISHED_EXECUTION"):
        cleanup.delete(c, "123", tmp_path / "backup", tmp_path / "result")
    result = json.loads((tmp_path / "result" / "manifest.json").read_text())
    assert [d["id"] for d in result["deleted"]] == IDS[:2]
    assert result["remaining"] == IDS[2:] and result["status"] == "failure"


def test_partial_delete_failure_keeps_the_backup_and_records_what_is_left(tmp_path):
    c = CleanupClient(fixtures(), fail_delete=IDS[1])
    with pytest.raises(RuntimeError, match="DELETE_FAILED"):
        run_both(tmp_path, c)
    result = json.loads((tmp_path / "result" / "manifest.json").read_text())
    assert result["status"] == "failure"
    assert result["deleted"] == [{"id": IDS[0], "name": "ARBW | Multi-site public REST sync"}]
    assert result["remaining"] == IDS[1:]
    assert all((tmp_path / "backup" / (wid + ".json")).exists() for wid in IDS)


def test_workflow_uploads_the_backup_before_the_delete_step_can_run():
    source = (DEPLOY.parents[1] / ".github/workflows/deploy-arbw-n8n.yml").read_text(encoding="utf-8")

    def step(name):
        block = source[source.index("- name: " + name):]
        return block[:block.index("      - name:", 10)]

    backup = step("ARBW旧Workflowの棚卸しとバックアップ書き出し")
    upload = step("ARBW旧Workflowのバックアップを削除前にArtifact保存")
    delete = step("ARBW旧Workflowの削除")
    assert source.index("id: deploy") < source.index(backup) < source.index(upload) < \
        source.index(delete)
    assert "steps.deploy.outcome == 'success'" in backup and "--phase backup" in backup
    assert "steps.cleanup_backup.outcome == 'success'" in upload
    assert "if-no-files-found: error" in upload and "retention-days: 90" in upload
    assert "name: arbw-n8n-cleanup\n" in upload
    # No always()/failure()/cancelled(): the default success() also holds for the delete step.
    condition = delete.splitlines()[2]
    assert "steps.cleanup_upload.outcome == 'success'" in condition
    assert "steps.cleanup_upload.outputs.artifact-id != ''" in condition
    assert "always()" not in condition and "cancelled()" not in condition
    assert "ARBW_BACKUP_ARTIFACT_ID: ${{ steps.cleanup_upload.outputs.artifact-id }}" in delete
    assert "--phase delete" in delete
    for block in (backup, upload, delete):
        assert "github.event.pull_request.number == 164" in block
    assert 'ARBW_CLEANUP_PR_NUMBER: "164"' in backup and 'ARBW_CLEANUP_PR_NUMBER: "164"' in delete
