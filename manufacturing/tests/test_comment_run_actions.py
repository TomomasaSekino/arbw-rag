"""C1-C7 owner comment execution: parsing, permission structure, and safe result."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMENT = ROOT / ".github/workflows/run-arbw-n8n-comment.yml"
SHARED = ROOT / ".github/workflows/run-arbw-n8n.yml"
PARSER = ROOT / "manufacturing/deploy/parse_arbw_comment.py"
REPORT = ROOT / "manufacturing/deploy/report_arbw_comment.py"
RUNNER = ROOT / "manufacturing/deploy/run_arbw_workflow.py"


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


@pytest.mark.parametrize("body,expected", [
    ("/arbw-run sync", ("sync", "")),
    ("/arbw-run sync\n", ("sync", "")),
    ("  /arbw-run sync  ", ("sync", "")),
    ("/arbw-run search-check", ("search-check", "")),
    ("/arbw-run article-api-check", ("article-api-check", "")),
    ("/arbw-run article-list-export", ("article-list-export", "")),
    ("/arbw-run keyword-register", ("keyword-register", "")),
    ("/arbw-run keyword-register-incremental", ("keyword-register-incremental", "")),
    ("/arbw-run search-check 釣りのコツ", ("search-check", "釣りのコツ")),
    ("/arbw-run search-check " + "x" * 200, ("search-check", "x" * 200)),
])
def test_owner_command_accepts_only_exact_workflows(body,expected):
    assert module(PARSER,"comment_parser").parse_command(body)==expected


@pytest.mark.parametrize("body", [
    "/arbw-run migrate",
    "/arbw-run typo",
    "/arbw-run sync secret-query",
    "/arbw-run article-api-check extra",
    "/arbw-run article-list-export extra",
    "/arbw-run keyword-register extra",
    "/arbw-run embedding-eval",
    "/arbw-run embedding-eval foo",
    "/arbw-run search-check " + "x" * 201,
    "/arbw-run sync\nmalicious",
    "/arbw-run sync\n/arbw-run migrate",
    "/arbw-run sync\r/arbw-run migrate",
    "please /arbw-run sync",
    "/arbw-run  sync",
    "/arbw-run sync extra",
    "/arbw-run sync; echo exploit",
    "/arbw-run search-check x\ny",
])
def test_owner_command_rejects_invalid_and_multiline(body):
    assert module(PARSER,"comment_parser_bad").parse_command(body) is None


def test_isolated_python_parser_accept_and_reject(tmp_path):
    output=tmp_path/"out"
    for body,accepted in (("/arbw-run search-check 釣り","true"),
                          ("/arbw-run sync\n","true"),
                          ("/arbw-run migrate","false"),
                          ("/arbw-run sync\ncommand","false")):
        output.write_text("",encoding="utf-8")
        p=subprocess.run(
            [sys.executable,"-I",str(PARSER)],
            env={**os.environ,"ARBW_COMMENT_BODY":body,"GITHUB_OUTPUT":str(output)},
            text=True,capture_output=True,check=False,timeout=10)
        assert p.returncode==0,p.stderr
        fields=dict(line.split("=",1) for line in output.read_text().splitlines())
        assert fields["accepted"]==accepted
        if accepted=="true":
            assert fields["workflow"]==("sync" if body.startswith("/arbw-run sync") else "search-check")
            assert fields["query"]==("" if body.startswith("/arbw-run sync") else "釣り")


def test_comment_workflow_permissions_reusable_execution_and_no_injection():
    comment=COMMENT.read_text(encoding="utf-8")
    shared=SHARED.read_text(encoding="utf-8")
    assert re.search(r"(?m)^  issue_comment:\s*$",comment)
    assert "types: [created]" in comment
    assert "github.event.comment.author_association == 'OWNER'" in comment
    assert "github.event.comment.user.login == github.repository_owner" in comment
    permissions=re.search(r"(?ms)^permissions:\n(.*?)(?=\n\S|\Z)",comment)
    assert permissions
    actual=dict(re.findall(r"(?m)^  ([a-z-]+): (read|write)$",permissions.group(1)))
    assert actual=={"contents":"read","issues":"write",
                    "pull-requests":"write","actions":"read"}
    assert "ARBW_COMMENT_BODY: ${{ github.event.comment.body }}" in comment
    assert "run: python3 -I manufacturing/deploy/parse_arbw_comment.py" in comment
    assert "run: python3 -I manufacturing/deploy/report_arbw_comment.py" in comment
    # Direct interpolation into shell commands is never permitted.
    lines=comment.splitlines()
    for idx,line in enumerate(lines):
        if re.match(r"^\s*run:\s*(?:\||>)?\s*$",line):
            indent=len(line)-len(line.lstrip())
            for next_line in lines[idx+1:]:
                if next_line.strip() and len(next_line)-len(next_line.lstrip())<=indent:
                    break
                assert "github.event.comment.body" not in next_line
        elif re.search(r"\brun:",line):
            assert "github.event.comment.body" not in line
    assert "uses: ./.github/workflows/run-arbw-n8n.yml" in comment
    assert "needs.validate-comment.outputs.accepted == 'true'" in comment
    assert "secrets: inherit" in comment
    assert "workflow_call:" in shared and "workflow_dispatch:" in shared
    assert shared.count("group: arbw-n8n-run")==1
    assert "cancel-in-progress: false" in shared
    assert "luna-arbw-host" in shared and "timeout-minutes: 65" in shared
    assert "ARBW_COMMENT_AUTHORIZED:" in shared
    assert "name: arbw-run-result" in shared
    assert "actions/download-artifact@" in comment
    assert "gh api -X POST" in comment
    assert "content=eyes" in comment
    assert "if: always()" in shared


def test_runner_verifies_owner_and_comment_action(monkeypatch):
    sys.path.insert(0,str(RUNNER.parent))
    try:
        runner=module(RUNNER,"arbw_run_comment")
    finally:
        sys.path.pop(0)
    monkeypatch.setattr(runner.os,"geteuid",lambda:501)
    safe={"RUNNER_NAME":"luna-arbw-host","GITHUB_REPOSITORY_OWNER":"owner",
          "GITHUB_ACTOR":"owner","GITHUB_TRIGGERING_ACTOR":"owner",
          "GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"issue_comment",
          "GITHUB_EVENT_ACTION":"created","ARBW_COMMENT_AUTHORIZED":"true"}
    for key,value in safe.items():
        monkeypatch.setenv(key,value)
    runner.verify()
    for key,bad in (
        ("ARBW_COMMENT_AUTHORIZED","false"),
        ("GITHUB_EVENT_ACTION","edited"),
        ("GITHUB_ACTOR","attacker"),
        ("GITHUB_REF","refs/heads/not-main"),
    ):
        monkeypatch.setenv(key,bad)
        with pytest.raises(RuntimeError):
            runner.verify()
        monkeypatch.setenv(key,safe[key])


def test_reply_remasks_secrets_retains_sync_failures_and_rejected_window(monkeypatch):
    sys.path.insert(0,str(REPORT.parent))
    try:
        report=module(REPORT,"arbw_comment_report")
    finally:
        sys.path.pop(0)
    monkeypatch.setenv("ARBW_RUN_WEBHOOK_TOKEN","private-secret-value")
    artifact={
        "workflow":"sync",
        "result":"failure",
        "message":"ASFNPS投稿時間帯のため実行を拒否しました",
        "failures":[{"node":"Webhook",
                     "error":{"message":"Bearer abc123 sk-1234567890abcdef",
                              "description":"token=private-secret-value"}}],
        "headers":{"authorization":"Bearer secret"},
        "raw":"ghp_" + "q"*32,
    }
    rendered=report.build_report(
        "sync","failure",
        "https://github.com/owner/ARBW/actions/runs/111",
        artifact,
    )
    assert "結果: **failure**" in rendered
    assert "Actions: https://github.com/owner/ARBW/actions/runs/111" in rendered
    assert "ASFNPS投稿時間帯" in rendered
    assert '"failures"' in rendered
    for value in ("abc123","private-secret-value","ghp_"+"q"*32,
                  "sk-1234567890abcdef",'"headers"','"authorization"'):
        assert value not in rendered
    assert "***" in rendered
    assert report.build_report("search-check","success","https://github.com/a/b/actions/runs/1",
                               {"status":"ok"}).find("結果: **success**") >= 0


def test_all_workflow_action_pins_use_complete_commit_shas():
    """B1: all remote workflow action refs must be full 40-character SHAs."""
    workflow_dir = ROOT / ".github/workflows"
    for path in (*workflow_dir.glob("*.yml"), *workflow_dir.glob("*.yaml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.search(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)", line)
            if not match:
                continue
            action = match.group(1)
            if action.startswith("./"):
                continue
            assert "@" in action, (path.name, action)
            sha = action.rsplit("@", 1)[1]
            assert re.fullmatch(r"[0-9a-fA-F]{40}", sha), (path.name, action)
    comment = COMMENT.read_text(encoding="utf-8")
    assert "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093" in comment


def test_export_reply_only_contains_counts():
    report = module(REPORT, "arbw_export_report")
    result = report.build_report("article-list-export", "success", "https://github.com/o/r/actions/runs/1", {
        "result_count": 2, "sites": [
            {"site_id": "site-a.example", "shaman_queue": 1, "kw_file_llm": 0, "llm": 0, "null": 0},
            {"site_id": "site-b.example", "shaman_queue": 0, "kw_file_llm": 0, "llm": 1, "null": 0},
        ], "results": [{"title": "DO_NOT_POST_TITLE", "keyword": "DO_NOT_POST_KEYWORD"}],
    })
    assert "全記事数: 2" in result
    assert "| site-a.example | 1 | 0 | 0 | 0 |" in result
    assert "| site-b.example | 0 | 0 | 1 | 0 |" in result
    assert "DO_NOT_POST" not in result


@pytest.mark.parametrize("message,description", [
    ("ARBW_RESULT_ARTIFACT_UNAVAILABLE", "取得できませんでした"),
    ("ARBW_RESULT_ARTIFACT_INVALID", "内容が不正です"),
])
def test_export_reply_when_result_artifact_unusable(message, description):
    report = module(REPORT, "arbw_export_report_unusable")
    run_url = "https://github.com/o/r/actions/runs/1"
    result = report.build_report("article-list-export", "success", run_url, {
        "workflow": "article-list-export", "message": message,
    })
    assert "結果: **success**" in result
    assert f"Actions: {run_url}" in result
    assert message in result
    assert description in result
    assert "全記事数:" not in result
    assert "全件JSON:" not in result
