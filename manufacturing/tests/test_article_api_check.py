"""Article API production probe: mocked transport only; no credentials or live services."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import sys
import urllib.error

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "manufacturing/deploy"))
try:
    import article_api_check as probe
    import article_list_export as exporter
    import run_arbw_workflow as runner
finally:
    sys.path.pop(0)


def prepare(monkeypatch, *, problem=None):
    marker = "PRIVATE_PROBE_TEST_VALUE"
    rows = [
        dict(site_id="site-a.example", wp_post_id="1", title=marker, url="https://example.invalid/1",
             keyword=None, keyword_source=None, keyword_evidence=None),
        dict(site_id="site-b.example", wp_post_id="1", title=marker, url="https://example.invalid/2",
             keyword=marker, keyword_source="llm", keyword_evidence={"sample": marker}),
    ]
    events = []
    artifacts = []
    class Client:
        def __init__(self, key):
            pass
        def all(self, kind):
            assert kind == "credentials"
            return [{"name": "ARBW / Search Caller", "type": "httpHeaderAuth", "id": "caller1"}]
        def request(self, method, path, data):
            events.append("PATCH")
            assert method == "PATCH" and path == "/credentials/caller1"
            assert data["data"]["value"] == "Bearer " + marker
            if problem == "patch":
                raise RuntimeError(marker)
    def call(path, payload, credential, *, media_type="application/json"):
        events.append("POST")
        if credential is None:
            return (200 if problem == "auth" else 403), None
        assert credential == marker
        if media_type != "application/json":
            return 415, None
        if path == "":
            if payload:
                return 400, None
            if problem == "network":
                raise TimeoutError(marker)
            if problem == "duplicate":
                return 200, {"result_count": 2, "results": [rows[0], rows[0]]}
            if problem == "empty":
                return 200, {"result_count": 0, "results": []}
            return 200, {"result_count": 2, "results": rows}
        if not payload["site_id"]:
            return 400, None
        row = next((r for r in rows if r["site_id"] == payload["site_id"]
                    and r["wp_post_id"] == payload["wp_post_id"]), None)
        if row is None:
            return 404, None
        raw = "<p>" + marker + "</p>"
        digest = hashlib.sha256(raw.encode()).hexdigest()
        return 200, dict(title=row["title"], url=row["url"],
                         wp_modified_at="2026-11-29T00:00:00Z", body=raw,
                         content_sha256="0"*64 if problem == "hash" else digest)
    monkeypatch.setattr(probe, "N8n", Client)
    monkeypatch.setattr(probe.secrets, "token_urlsafe", lambda n: marker)
    monkeypatch.setattr(probe, "call", call)
    return marker, events, artifacts


def test_full_probe_all_articles_and_negative_cases(monkeypatch, capsys):
    marker, events, artifacts = prepare(monkeypatch)
    probe.check(artifacts.append)
    result = artifacts[0]
    assert events == ["PATCH"] + ["POST"] * 10
    assert result["result"] == "success"
    assert result["result_count"] == result["bodies_checked"] == 2
    assert result["sites"] == [
        {"site_id": "site-a.example", "article_count": 1, "undecided_count": 1},
        {"site_id": "site-b.example", "article_count": 1, "undecided_count": 0},
    ]
    assert result["checks"]["A03"] == result["checks"]["A04"] == "pass"
    assert result["checks"]["body_missing"] == 404
    assert marker not in json.dumps(result) + str(capsys.readouterr())


@pytest.mark.parametrize("problem,code", [
    ("patch", "AUTH_SETUP_FAILED"), ("network", "A03_LIST_FAILED"),
    ("duplicate", "LIST_DUPLICATE"), ("empty", "LIST_COUNT"),
    ("hash", "BODY_HASH_MISMATCH"), ("auth", "NEGATIVE_HTTP_200"),
])
def test_failure_artifact_safe_and_nonzero(monkeypatch, capsys, problem, code):
    marker, events, artifacts = prepare(monkeypatch, problem=problem)
    with pytest.raises(RuntimeError, match="ARBW_ARTICLE_API_CHECK_FAILED") as exc:
        probe.check(artifacts.append)
    assert artifacts[0]["result"] == "failure"
    assert artifacts[0]["error"] == code
    if problem == "patch":
        assert events == ["PATCH"]
    assert marker not in json.dumps(artifacts) + str(exc.value) + str(capsys.readouterr())


def test_dispatch_stays_behind_owner_and_time_guards(monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "verify", lambda: calls.append("verify"))
    monkeypatch.setattr(runner, "forbidden_now", lambda now: False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setattr(probe, "check", lambda writer: calls.append("check"))
    runner.run("article-api-check")
    assert calls == ["verify", "check"]
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("ARBW_POST_MERGE_PR", "149")
    with pytest.raises(RuntimeError):
        runner.run("article-api-check")
    assert calls == ["verify", "check", "verify"]


def test_transport_has_bounded_response_and_no_error_body(monkeypatch):
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, size):
            assert size == probe.MAX_BYTES + 1
            return b'{}'
    def urlopen(req, timeout):
        assert req.full_url == probe.BASE
        assert req.get_header("Authorization") == "Bearer " + "fixture-value"
        assert timeout == probe.TIMEOUT
        return Response()
    monkeypatch.setattr(probe.urllib.request, "urlopen", urlopen)
    assert probe.call("", {}, "fixture-value") == (200, {})
    def denied(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "private error", None, None)
    monkeypatch.setattr(probe.urllib.request, "urlopen", denied)
    assert probe.call("", {}, None) == (403, None)


def test_export_all_rows_separate_from_summary(monkeypatch, tmp_path, capsys):
    marker, events, summaries = prepare(monkeypatch)
    target = tmp_path / "arbw-article-list.json"
    monkeypatch.setattr(exporter, "EXPORT", target)
    exporter.export(summaries.append)
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert events == ["PATCH", "POST"]
    assert payload["result_count"] == len(payload["results"]) == 2
    assert all(set(row) == probe.LIST_KEYS for row in payload["results"])
    assert payload["results"][1]["keyword_evidence"] == {"sample": marker}
    assert summaries == [{
        "workflow": "article-list-export", "result": "success", "result_count": 2,
        "sites": [
            {"site_id": "site-a.example", "shaman_queue": 0, "kw_file_llm": 0, "llm": 0, "null": 1},
            {"site_id": "site-b.example", "shaman_queue": 0, "kw_file_llm": 0, "llm": 1, "null": 0},
        ],
    }]
    assert marker not in json.dumps(summaries) + str(capsys.readouterr())


@pytest.mark.parametrize("problem,code", [
    ("http", "LIST_HTTP_503"), ("network", "A03_LIST_FAILED"), ("duplicate", "LIST_DUPLICATE"),
])
def test_export_failure_no_full_artifact(monkeypatch, tmp_path, problem, code):
    marker, events, summaries = prepare(monkeypatch, problem=problem)
    if problem == "http":
        monkeypatch.setattr(probe, "call", lambda *args: (503, None))
    target = tmp_path / "arbw-article-list.json"
    target.write_text("stale", encoding="utf-8")
    monkeypatch.setattr(exporter, "EXPORT", target)
    with pytest.raises(RuntimeError, match="ARBW_ARTICLE_LIST_EXPORT_FAILED"):
        exporter.export(summaries.append)
    assert summaries[0]["result"] == "failure"
    assert summaries[0]["error"] == code
    assert not target.exists()


def test_export_dispatch_behind_owner_and_time_guards(monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "verify", lambda: calls.append("verify"))
    monkeypatch.setattr(runner, "forbidden_now", lambda now: False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setattr(exporter, "export", lambda writer: calls.append("export"))
    runner.run("article-list-export")
    assert calls == ["verify", "export"]
