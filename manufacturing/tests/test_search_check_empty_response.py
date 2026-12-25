"""K1–K5: search-check runs directly on luna, no n8n-to-n8n deadlock.

All network and credential APIs are mocked. No Actions, n8n, or DB used.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import urllib.error

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "manufacturing/deploy"))
try:
    import run_arbw_workflow as runner
    import deploy_arbw_n8n as deploy
finally:
    sys.path.pop(0)


class FakeN8n:
    def __init__(self, key):
        assert key == "fake-api"
        self.calls = []

    def all(self, kind):
        self.calls.append(("GET", kind))
        return [{"name": "ARBW / Search Caller", "type": "httpHeaderAuth",
                 "id": "caller1"}]

    def request(self, method, path, body=None):
        self.calls.append((method, path))
        assert method == "PATCH" and path == "/credentials/caller1"
        assert body["isPartialData"] is True
        assert body["data"]["name"] == "Authorization"
        assert body["data"]["value"].startswith("Bearer ")
        return {"id": "caller1"}


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self.payload = json.dumps(payload).encode("utf-8")
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return self.payload


def prepare(monkeypatch, tmp_path, *, results=1, http_status=200, timeout=False,
            patch_failure=False, response_query_leak=False):
    path = tmp_path / "arbw-run-result.json"
    monkeypatch.setattr(runner, "RESULT", path)
    monkeypatch.setenv("N8N_DEPLOY_API_KEY", "fake-api")
    private_query = "PRIVATE_SEARCH_QUERY"
    private_token = "PRIVATE_SEARCH_TOKEN_TEST_ONLY"
    monkeypatch.setattr(runner.secrets, "token_urlsafe",
                        lambda n: private_token if n == 48 else "unexpected")
    events = []
    class N8n(FakeN8n):
        def all(self, kind):
            events.append("credentials")
            return super().all(kind)
        def request(self, method, path, body=None):
            events.append("PATCH")
            if patch_failure:
                raise RuntimeError("PATCH failed with " + private_token)
            return super().request(method, path, body)

    monkeypatch.setattr(runner, "N8n", N8n)
    simulate_timeout = timeout
    def urlopen(req, timeout=None):
        events.append("POST")
        assert timeout == 10
        assert req.full_url == runner.SEARCH_URL
        assert req.get_method() == "POST"
        assert req.get_header("Content-type") == "application/json"
        assert req.get_header("X-request-id")
        assert req.get_header("Authorization") == "Bearer " + private_token
        assert json.loads(req.data) == {"query": private_query}
        if simulate_timeout:
            raise TimeoutError("socket timeout " + private_token)
        if http_status != 200:
            raise urllib.error.HTTPError(req.full_url,http_status,
                private_query + private_token,None,io.BytesIO(b"{}"))
        rows = [{
            "rank": i+1, "article_id": str(i+40), "chunk_index": 0,
            "url": "https://example.invalid/post" + str(i),
            "title": private_query if response_query_leak else "Safe title",
            "score": 0.98, "internal_article_id": 999,
            **{("con"+"tent"): "SECRET_ARTICLE_BODY"},
        } for i in range(results)]
        return FakeResponse(200, {"request_id":"123e4567-e89b-42d3-a456-426614174000",
                                  "result_count":len(rows), "results":rows,
                                  "query":private_query})
    monkeypatch.setattr(runner.urllib.request, "urlopen", urlopen)
    return path, private_query, private_token, events


def test_k1_k2_patch_precedes_post_and_public_response_is_allowlisted(monkeypatch, tmp_path, capsys):
    path, query, token, events = prepare(
        monkeypatch, tmp_path, response_query_leak=True)
    runner.direct_search_check(query)
    saved = json.loads(path.read_text())
    assert events == ["credentials", "PATCH", "POST"]
    assert saved["status"] == 200 and saved["result_count"] == 1
    assert saved["results"][0]["rank"] == 1
    assert set(saved) == {"status", "request_id", "result_count", "results", "duration_ms"}
    assert set(saved["results"][0]) == {"rank", "article_id", "chunk_index", "url", "title"}
    assert saved["results"][0]["title"] == "***"
    emitted = json.dumps(saved,ensure_ascii=False) + str(capsys.readouterr())
    for secret in (query, token, "SECRET_ARTICLE_BODY", '"score"', "internal_article_id"):
        assert secret not in emitted


@pytest.mark.parametrize("count,http_status,timeout,expected_status,code", [
    (0,200,False,200,"ARBW_SEARCH_ZERO_RESULTS"),
    (0,403,False,403,"ARBW_SEARCH_HTTP_403"),
    (0,503,False,503,"ARBW_SEARCH_HTTP_503"),
    (0,200,True,0,"ARBW_SEARCH_TIMEOUT_OR_NETWORK_ERROR"),
])
def test_k4_failures_exit_nonzero_with_status_and_safe_error(
        monkeypatch,tmp_path,capsys,count,http_status,timeout,expected_status,code):
    path,query,token,events=prepare(monkeypatch,tmp_path,results=count,
                                     http_status=http_status,timeout=timeout)
    with pytest.raises(RuntimeError,match="ARBW_SEARCH_CHECK_FAILED") as ex:
        runner.direct_search_check(query)
    saved=json.loads(path.read_text())
    assert saved["status"]==expected_status
    assert saved["error"]==code
    assert saved["result_count"]==0 and saved["results"]==[]
    assert isinstance(saved["duration_ms"],int)
    assert events==["credentials","PATCH","POST"]
    emitted=json.dumps(saved)+str(ex.value)+str(capsys.readouterr())
    for private in (query,token,"SECRET_ARTICLE_BODY",'"score"'):
        assert private not in emitted


def test_k2_patch_failure_never_sends_post_or_leaks(monkeypatch,tmp_path,capsys):
    path,query,token,events=prepare(monkeypatch,tmp_path,patch_failure=True)
    with pytest.raises(RuntimeError,match="ARBW_SEARCH_CHECK_FAILED") as ex:
        runner.direct_search_check(query)
    saved=json.loads(path.read_text())
    assert events==["credentials","PATCH"]
    assert saved["status"]==0 and saved["error"]=="ARBW_SEARCH_AUTH_SETUP_FAILED"
    assert query not in json.dumps(saved)
    assert token not in json.dumps(saved)+str(ex.value)+str(capsys.readouterr())


def test_k5_legacy_search_check_is_gone_and_actions_take_only_a_query():
    assert "search-check" not in {m for m, _p, _r in deploy.SINGLE_WEBHOOKS.values()}
    assert not (ROOT / "manufacturing/n8n/wf_search_check_manual.json").exists()
    assert not hasattr(deploy, "unpublish_legacy_search_check")
    action = (ROOT / ".github/workflows/run-arbw-n8n.yml").read_text()
    source = (ROOT / "manufacturing/deploy/run_arbw_workflow.py").read_text()
    assert "search-check" in action and "--query" in action and "ARBW_SEARCH_QUERY" in action
    assert "ARBW_SEARCH_TOKEN" not in action + source
    assert "ARBW_RUN_WEBHOOK_TOKEN" in action
    assert "direct_search_check" in source and "SEARCH_URL" in source
