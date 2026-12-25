"""Actions sync failure detection: isolated fixtures, no network or secrets."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
sys.path.insert(0, str(DEPLOY))
try:
    import run_arbw_workflow as runner
    import sync_diagnostics as diag
finally:
    sys.path.pop(0)


def item(json_data):
    return {"json": json_data}


def execution(nonce="ours"):
    return {
        "id": "1324", "workflowId": "sync-workflow",
        "data": {"resultData": {"runData": {
            "ARBW Run Webhook": [{
                "data": {"main": [[item({"body": {"nonce": nonce}})]]}
            }],
            "Shared article GET": [
                {"data": {"main": [[], [
                    item({"wp_post_id": "42", "siteId": "site-a",
                          "error": {"message": "HTTP request failed 500",
                                    "description": "service unavailable",
                                    "httpCode": 500},
                          "headers": {"Authorization": "Bearer DONT_LEAK"}})
                ]]}}
            ],
            "Validate complete listing": [
                {"data": {"main": [[item({
                    "diagnostic_code": "ARBW_INVENTORY_INCOMPLETE",
                    "posts": [dict(content="SECRET ARTICLE")],
                })]]}}
            ],
            "Build candidates": [
                {"data": {"main": [[item({
                    "wp_post_id": None,
                    "difference_type": "ingress_failed",
                    "diagnostic_code": "ARBW_CANDIDATES_INVALID",
                    "secret": "API_KEY_VALUE",
                })]]}}
            ],
            "Commit TX06 embeddings": [
                {"error": {"message": "database failure",
                           "description": "constraint violation"},
                 "data": {"main": [[item({"wp_post_id": "75",
                                         "site_id": "site-b",
                                          "vector_values": [0.1, 0.2]})]]}}
            ],
            "Candidate route": [
                {"data": {"main": [[], [item({
                    "wp_post_id": "100", "difference_type": "upsert"
                })]]}}
            ],
        }}}
    }


def test_nonce_matching_selects_only_exact_run(monkeypatch):
    wrong = execution("another")
    wrong["id"] = "1325"
    good = execution()
    calls = []
    def api(path):
        calls.append(path)
        if path.startswith("/workflows?"):
            return {"data": [{"id": "sync-workflow", "name": "sync"}]}
        if path.startswith("/executions?"):
            return {"data": [
                {"id": "1325", "startedAt": "2026-11-16T04:12:40Z"},
                {"id": "1324", "startedAt": "2026-11-16T04:12:39Z"},
            ]}
        if path == "/executions/1325?includeData=true":
            return wrong
        if path == "/executions/1324?includeData=true":
            return good
        raise AssertionError(path)
    actual = diag.matching_execution(
        api, "sync", "ours", 1794802340, runner.stamped, runner.nonce_in,
        attempts=1)
    assert actual["id"] == "1324"
    assert "/executions/1324?includeData=true" in calls


def test_error_branches_exceptions_and_safe_codes_are_extracted():
    rows = diag.failures(execution())
    names = [f["node"] for f in rows]
    assert names == ["Shared article GET", "Validate complete listing",
                     "Build candidates", "Commit TX06 embeddings"]
    http = rows[0]
    assert http["run_index"] == 0
    assert http["error"]["message"] == "HTTP request failed 500"
    assert http["error"]["description"] == "service unavailable"
    assert http["httpCode"] == 500
    assert http["wp_post_id"] == "42"
    assert http["site_id"] == "site-a"
    assert rows[1]["error"]["message"] == "ARBW_INVENTORY_INCOMPLETE"
    assert rows[2]["error"]["message"] == "ARBW_CANDIDATES_INVALID"
    assert rows[3]["wp_post_id"] == "75"
    assert rows[3]["site_id"] == "site-b"
    rendered = json.dumps(rows)
    for forbidden in ("DONT_LEAK", "SECRET ARTICLE", "API_KEY_VALUE",
                      "vectors", "Authorization", "Bearer"):
        assert forbidden not in rendered


def test_error_messages_are_bounded_and_sensitive_text_rejected():
    assert len(diag.safe_text("request failed " * 90)) == 500
    assert diag.record("Embedding API", 0)["node"] == "Embedding API"
    assert diag.safe_text("authorization" + ": " + "Bearer hidden") == "authorization: ***"
    assert diag.safe_text("https://internal.invalid/private") == "https://internal.invalid/private"
    assert diag.safe_text("<p>content</p>") == "<p>content</p>"
    assert diag.safe_text("chunk body missing") == "chunk body missing"
    assert diag.safe_text("sk-" + "x" * 40) == "***"
    assert diag.record("Node", 2, {"httpCode": "999",
                                   "message": "Bad request"})["httpCode"] is None


def test_review_b1_preserves_voyage_and_database_errors():
    cases = (
        ('{"detail":"Request to model voyage-4-large failed. '
         'The max allowed tokens per submitted batch is 120000."}',
         '{"detail":"Request to model voyage-4-large failed. '
         'The max allowed tokens per submitted batch is 120000."}'),
        ('duplicate key value violates unique constraint "uq_generation_open"',
         'duplicate key value violates unique constraint "uq_generation_open"'),
        ('Authorization failed - please check your credentials',
         'Authorization failed - please check your credentials'),
        ('ARBW_TX05_BODY_EMPTY', 'ARBW_TX05_BODY_EMPTY'),
        ('ARBW_TX05_TOO_MANY_CHUNKS', 'ARBW_TX05_TOO_MANY_CHUNKS'),
    )
    for raw, expected in cases:
        assert diag.safe_text(raw) == expected
    assert diag.safe_text("Bearer deadbeef1234") == "Bearer ***"
    assert diag.safe_text('Authorization: ' + 'Bearer secret-value') == 'Authorization: ***'
    assert diag.safe_text("error " + "sk-" + "x" * 32 + " tail") == "error *** tail"
    assert diag.safe_text("problem\ttrace\x00bad") == "problem trace bad"
    assert len(diag.safe_text("WordPress status 404. " * 60)) == 500


def test_business_failure_exits_nonzero_and_saves_artifact(monkeypatch, tmp_path):
    artifact = tmp_path / "arbw-run-result.json"
    monkeypatch.setattr(runner, "RESULT", artifact)
    monkeypatch.setattr(runner, "api", lambda path: _api(path))
    summary = {"processed_count": 1, "success_count": 0, "failure_count": 1,
               "execution_id": ["11111111-1111-4111-8111-111111111111"]}
    with pytest.raises(RuntimeError, match="ARBW_SYNC_FAILED"):
        runner.safe_sync_artifact("ours", 1794802340, parsed=summary)
    saved = json.loads(artifact.read_text())
    assert saved["failure_count"] == 1
    assert saved["n8n_execution_id"] == "1324"
    assert saved["failures"]


def _api(path):
    if path.startswith("/workflows?"):
        return {"data": [{"id": "sync-workflow", "name": "ARBW"}]}
    if path.startswith("/executions?"):
        return {"data": [{"id": "1324", "startedAt": "2026-11-16T04:12:39Z"}]}
    if path.startswith("/executions/1324?"):
        return execution()
    raise AssertionError(path)


def test_deferred_only_success_and_api_fail_closed(monkeypatch, tmp_path):
    result = diag.make_result(
        {"processed_count": 1, "success_count": 0, "failure_count": 0},
        {"id": "1324", "data": {"resultData": {"runData": {}}}})
    assert result["failures"] == []
    assert not diag.should_fail(result)
    assert diag.should_fail(diag.make_result({}, None))
    artifact = tmp_path / "arbw-run-result.json"
    monkeypatch.setattr(runner, "RESULT", artifact)
    monkeypatch.setattr(runner, "api", lambda _: (_ for _ in ()).throw(
        RuntimeError("private internal URL and secret")))
    with pytest.raises(RuntimeError, match="ARBW_SYNC_FAILED"):
        runner.safe_sync_artifact("ours", 1794802340,
                                  parsed={"failure_count": 0})
    saved = json.loads(artifact.read_text())
    assert saved["failures"][0]["error"]["message"] == "ARBW_DIAGNOSTICS_UNAVAILABLE"
    assert "private internal" not in json.dumps(saved)


def test_connected_secret_never_leaves_diagnostics(monkeypatch):
    monkeypatch.setenv("N8N_DEPLOY_API_KEY", "testsecret123")
    assert diag.safe_text("request failed testsecret123") == "request failed ***"


def test_no_write_on_untrusted_raw_inputs():
    raw = {"failure_count": 1, "raw_headers": "secret",
           "chunk": "secret body", "vector_values": [0.1],
           "prompt": "secret"}
    result = diag.make_result(raw, execution())
    dumped = json.dumps(result)
    assert "raw_headers" not in dumped
    assert '"chunk"' not in dumped
    assert '"vector"' not in dumped
    assert '"prompt"' not in dumped


def test_webhook_failure_saves_artifact_before_exit(monkeypatch, tmp_path):
    artifact = tmp_path / "arbw-run-result.json"
    monkeypatch.setattr(runner, "RESULT", artifact)
    monkeypatch.setattr(runner, "api", _api)
    with pytest.raises(RuntimeError):
        runner.save_webhook_error("sync", "ours", 1794802340, "ARBW_WEBHOOK_HTTP_500")
    saved = json.loads(artifact.read_text())
    assert saved["failures"][-1]["error"]["message"] == "ARBW_WEBHOOK_HTTP_500"


def test_main_returns_exit_one_for_business_failure(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_arbw_workflow.py", "--workflow", "sync"])
    def failing(_mode, query=None):
        raise RuntimeError("ARBW_SYNC_FAILED; see arbw-run-result artifact")
    monkeypatch.setattr(runner, "run", failing)
    with pytest.raises(SystemExit) as stopped:
        runner.main()
    assert stopped.value.code == 1
    assert "ARBW_N8N_RUN_NG" in capsys.readouterr().err


def test_handled_article_and_site_failure_are_reported_even_without_exception():
    ex = {"data": {"resultData": {"runData": {
        "Process candidate safely": [
            {"data": {"main": [[item({"wp_post_id": "77",
                                         "outcome_code": "ERROR"})]]}}
        ],
        "Site report": [
            {"data": {"main": [[item({"siteId": "site-a",
                                         "result_code": "FAILURE",
                                         "error_count": 1})]]}}
        ],
        "Result skipped": [
            {"data": {"main": [[item({"wp_post_id": "88",
                                         "outcome_code": "SKIPPED"})]]}}
        ],
    }}}}
    failures = diag.failures(ex)
    assert [f["node"] for f in failures] == [
        "Process candidate safely", "Site report"]
    assert failures[0]["error"]["message"] == "ARBW_ARTICLE_ERROR"
    assert failures[0]["wp_post_id"] == "77"
    assert failures[1]["error"]["message"] == "ARBW_SITE_FAILURE"
    assert failures[1]["site_id"] == "site-a"
    report = diag.make_result({"failure_count": 1}, ex)
    assert diag.should_fail(report)


def test_n8n_postgres_nested_permission_failure_preserves_server_message():
    """n8n PG node can put the SQL in description and PG text in errorDetails."""
    execution = {"data": {"resultData": {"runData": {
        "Commit TX06 embeddings": [{
            "data": {"main": [[], [{
                "json": {
                    "wp_post_id": "358", "siteId": "site-a.example",
                    "error": {
                        "message": "",
                        "description": "SELECT generation_id,phase_code FROM arbw.commit_tx06_embeddings(...)",
                        "errorDetails": {"rawErrorMessage": [
                            "permission denied for table embedding_condition"
                        ]},
                    },
                }
            }]]}
        }],
    }}}}
    result = diag.failures(execution)
    assert len(result) == 1
    assert result[0]["node"] == "Commit TX06 embeddings"
    assert result[0]["wp_post_id"] == "358"
    assert result[0]["site_id"] == "site-a.example"
    assert result[0]["error"]["message"] == (
        "permission denied for table embedding_condition")
    assert "SELECT" not in json.dumps(result)


def test_nested_postgres_cause_and_sql_are_not_exported():
    error = {"message": "", "description": "SELECT * FROM arbw.some_function($1,$2)",
             "cause": {"message": "permission denied for table embedding_condition"}}
    row = diag.record("Commit TX06 embeddings", 0, error, item({"wp_post_id": "358"}))
    assert row["error"]["message"] == "permission denied for table embedding_condition"
    assert "SELECT" not in json.dumps(row)


def test_pr128_post_merge_repair_requires_exact_owner_merge(monkeypatch):
    env = {
        "RUNNER_NAME": "luna-arbw-host",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REPOSITORY_OWNER": "test-owner",
        "GITHUB_ACTOR": "test-owner",
        "GITHUB_TRIGGERING_ACTOR": "test-owner",
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_ACTION": "closed",
        "ARBW_OWNER_MERGE_APPROVED": "true",
        "ARBW_POST_MERGE_PR": "128",
        "ARBW_GITHUB_PR_NUMBER": "128",
        "ARBW_GITHUB_PR_MERGED": "true",
    }
    monkeypatch.setattr(runner.os, "geteuid", lambda: 501)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    runner.verify()
    for name, invalid in (
        ("ARBW_GITHUB_PR_NUMBER", "127"),
        ("ARBW_GITHUB_PR_MERGED", "false"),
        ("GITHUB_EVENT_ACTION", "opened"),
        ("GITHUB_ACTOR", "unknown"),
        ("GITHUB_REF", "refs/heads/other"),
    ):
        with monkeypatch.context() as altered:
            altered.setenv(name, invalid)
            with pytest.raises(RuntimeError):
                runner.verify()


def test_post_merge_workflow_runs_migrate_then_sync_only_for_pr128():
    source = (DEPLOY.parent.parent / ".github/workflows/deploy-arbw-n8n.yml"
              ).read_text(encoding="utf-8")
    assert source.count("github.event.pull_request.number == 128") == 3
    i = source.index("manufacturing/deploy/deploy_arbw_n8n.py")
    j = source.index("--workflow migrate")
    k = source.index("--workflow sync")
    assert i < j < k
    assert source.count("ARBW_GITHUB_PR_MERGED:") == 7
    assert source.count("github.event.pull_request.number == 164") == 4

def test_pr148_post_merge_migrate_requires_exact_owner_merge(monkeypatch):
    env = {
        "RUNNER_NAME": "luna-arbw-host",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REPOSITORY_OWNER": "test-owner",
        "GITHUB_ACTOR": "test-owner",
        "GITHUB_TRIGGERING_ACTOR": "test-owner",
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_ACTION": "closed",
        "ARBW_OWNER_MERGE_APPROVED": "true",
        "ARBW_POST_MERGE_PR": "148",
        "ARBW_GITHUB_PR_NUMBER": "148",
        "ARBW_GITHUB_PR_MERGED": "true",
    }
    monkeypatch.setattr(runner.os, "geteuid", lambda: 501)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    runner.verify()
    for mode in ("sync", "search-check"):
        with pytest.raises(RuntimeError, match="PR148"):
            runner.run(mode)
    for name, invalid in (
        ("ARBW_POST_MERGE_PR", "128"),
        ("ARBW_GITHUB_PR_NUMBER", "128"),
        ("ARBW_GITHUB_PR_NUMBER", "149"),
        ("ARBW_GITHUB_PR_MERGED", "false"),
        ("ARBW_OWNER_MERGE_APPROVED", "false"),
        ("GITHUB_EVENT_ACTION", "opened"),
        ("GITHUB_ACTOR", "unknown"),
        ("GITHUB_TRIGGERING_ACTOR", "unknown"),
        ("GITHUB_REF", "refs/heads/other"),
    ):
        with monkeypatch.context() as altered:
            altered.setenv(name, invalid)
            with pytest.raises(RuntimeError):
                runner.verify()


def test_pr148_post_merge_workflow_only_migrates_after_deploy():
    source = (DEPLOY.parent.parent / ".github/workflows/deploy-arbw-n8n.yml"
              ).read_text(encoding="utf-8")
    assert source.count("github.event.pull_request.number == 148") == 2
    block = source.split("# One-shot R3 A01:", 1)[1].split("# One-shot R3 A03/A04:", 1)[0]
    assert source.index("manufacturing/deploy/deploy_arbw_n8n.py") < source.index(
        "# One-shot R3 A01:")
    assert 'ARBW_POST_MERGE_PR: "148"' in block
    assert "--workflow migrate" in block
    assert "--workflow sync" not in block
    assert "arbw-r3-a01-migration-result" in block

def test_pr149_post_merge_migrate_requires_exact_owner_merge(monkeypatch):
    env = {
        "RUNNER_NAME": "luna-arbw-host",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REPOSITORY_OWNER": "test-owner",
        "GITHUB_ACTOR": "test-owner",
        "GITHUB_TRIGGERING_ACTOR": "test-owner",
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_ACTION": "closed",
        "ARBW_OWNER_MERGE_APPROVED": "true",
        "ARBW_POST_MERGE_PR": "149",
        "ARBW_GITHUB_PR_NUMBER": "149",
        "ARBW_GITHUB_PR_MERGED": "true",
    }
    monkeypatch.setattr(runner.os, "geteuid", lambda: 501)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    runner.verify()
    for mode in ("sync", "search-check"):
        with pytest.raises(RuntimeError, match="PR149"):
            runner.run(mode)
    for name, invalid in (
        ("ARBW_POST_MERGE_PR", "128"),
        ("ARBW_GITHUB_PR_NUMBER", "128"),
        ("ARBW_GITHUB_PR_NUMBER", "150"),
        ("ARBW_GITHUB_PR_MERGED", "false"),
        ("ARBW_OWNER_MERGE_APPROVED", "false"),
        ("GITHUB_EVENT_ACTION", "opened"),
        ("GITHUB_ACTOR", "unknown"),
        ("GITHUB_TRIGGERING_ACTOR", "unknown"),
        ("GITHUB_REF", "refs/heads/other"),
    ):
        with monkeypatch.context() as altered:
            altered.setenv(name, invalid)
            with pytest.raises(RuntimeError):
                runner.verify()


def test_pr149_post_merge_workflow_only_migrates_after_deploy():
    source = (DEPLOY.parent.parent / ".github/workflows/deploy-arbw-n8n.yml"
              ).read_text(encoding="utf-8")
    assert source.count("github.event.pull_request.number == 149") == 2
    block = source.split("# One-shot R3 A03/A04:", 1)[1]
    assert source.index("manufacturing/deploy/deploy_arbw_n8n.py") < source.index(
        "# One-shot R3 A03/A04:")
    assert 'ARBW_POST_MERGE_PR: "149"' in block
    assert "--workflow migrate" in block
    assert "--workflow sync" not in block
    assert "arbw-r3-article-api-migration-result" in block
