"""A02 contract tests without production calls."""
import importlib.util
from pathlib import Path
import sys
import json

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))
try:
    import keyword_registration as k
    import deploy_arbw_n8n as d
finally:
    sys.path.pop(0)

SINGLE = ROOT / "n8n/arbw/wf_arbw.json"
# Every credential prepare_single() needs; the keyword tests override the shared ones.
OTHER_CREDENTIALS = [
    dict(type="postgres", name="ARBW / Postgres Migrator", id="pg_mig"),
    dict(type="postgres", name="ARBW / Postgres Search", id="pg_search"),
    dict(type="httpHeaderAuth", name="ARBW / Voyage", id="voyage"),
    dict(type="httpHeaderAuth", name="ARBW / Search Caller", id="caller"),
]


def test_queue_mapping_and_conflicts():
    articles = {("site-a.example", "12"): {}}
    rows = [dict(site_id="sitea", wp_post_id="12", keyword="a"),
            dict(site_id="site-a.example", wp_post_id="12", keyword="b"),
            dict(site_id="unknown", wp_post_id="12", keyword="c"),
            dict(site_id="sitea", wp_post_id="99", keyword="d")]
    matched, skipped = k.queue_matches(rows, articles)
    assert len(matched[("site-a.example", "12")]) == 2
    assert skipped == {"unknown_site": 1, "missing_article": 1}


def test_budget_reserves_before_generate(monkeypatch):
    job = k.Job(True)
    calls = []
    def worker(op, **kw):
        calls.append(op)
        return {"totalTokens": 10000}
    monkeypatch.setattr(job, "worker", worker)
    job.spent = k.LIMIT - 1
    with pytest.raises(k.Halt, match="COST_LIMIT"):
        job.llm("test", {})
    assert calls == ["count"]


def test_usage_and_invalid_output(monkeypatch):
    job = k.Job(True)
    def worker(op, **kw):
        if op == "count":
            return {"totalTokens": 100}
        return {"usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 3,
                                  "thoughtsTokenCount": 2},
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "not json"}]}}]}
    monkeypatch.setattr(job, "worker", worker)
    with pytest.raises(k.Invalid):
        job.llm("test", {})
    assert job.spent == 100*300 + 5*2500
    assert job.summary["usage"]["calls"] == 1
    assert job.reserved == 0


def test_worker_contract():
    w = json.loads(SINGLE.read_text())
    nodes = {n["name"]: n for n in w["nodes"]}
    assert nodes["Keyword Webhook"]["parameters"]["authentication"] == "headerAuth"
    assert nodes["Read SHAMAN queue"]["parameters"]["sheetName"]["value"] == "記事キュー"
    assert all(n["type"] not in ("n8n-nodes-base.googleDrive", "n8n-nodes-base.extractFromFile") for n in w["nodes"])
    assert "xlsx" not in json.dumps(w)
    assert nodes["Gemini generateContent"]["retryOnFail"] is False
    assert "responseMimeType:'application/json'" in nodes["Gemini generateContent"]["parameters"]["jsonBody"]
    sql = (ROOT / "sql/n8n_insert_article_keyword.sql").read_text()
    assert nodes["Insert keyword"]["parameters"]["query"] == sql
    assert "ON CONFLICT(article_id) DO NOTHING" in sql
    assert "search_suppression" in sql and "published_at IS NOT NULL" in sql
    assert "gw.content_sha256=" in sql
    credentials = OTHER_CREDENTIALS + [
        dict(type="postgres", name="ARBW / Postgres", id="pg"),
        dict(type="googleApi", name="Google / Sheets", id="sheets"),
        dict(type="googlePalmApi", name="Gemini API", id="gemini"),
    ]
    prepared = d.prepare_single(w, credentials, {"id": "run", "name": "ARBW / Run Webhook"})
    n = {x["name"]: x for x in prepared["nodes"]}
    assert n["Read SHAMAN queue"]["credentials"]["googleApi"]["id"] == "sheets"
    assert n["Gemini generateContent"]["credentials"]["googlePalmApi"]["id"] == "gemini"
    assert n["Insert keyword"]["credentials"]["postgres"]["id"] == "pg"


@pytest.mark.parametrize("payload", [None, {}, {"site_id": "site-a.example", "count": 0, "keywords": []}])
def test_invalid_seed_precedes_writes(monkeypatch, tmp_path, payload):
    job = k.Job(True)
    calls = []
    path = tmp_path / "missing-or-invalid.json"
    if payload is not None:
        path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(k, "SEED_PATH", path)
    monkeypatch.setenv("ARBW_RUN_WEBHOOK_TOKEN", "fixture")
    class Fake:
        def __init__(self, key): pass
        def all(self, kind):
            return [dict(type="httpHeaderAuth", name="ARBW / Search Caller", id="caller")]
        def request(self, *args): pass
    monkeypatch.setattr(k, "N8n", Fake)
    monkeypatch.setattr(job, "get_articles", lambda: {
        ("site-a.example", "1"): dict(keyword=None, keyword_source=None)})
    def worker(op, **kwargs):
        calls.append(op)
        assert op == "queue"
        return dict(rows=[dict(site_id="sitea", wp_post_id="1", keyword="x")])
    monkeypatch.setattr(job, "worker", worker)
    with pytest.raises(k.Halt, match="SEED_INVALID"):
        job.run()
    assert job.stage == "SEED"
    assert calls == ["queue"]


def test_reviewed_seed_counts_and_duplicate_row():
    data = json.loads(k.SEED_PATH.read_text(encoding="utf-8"))
    seed = k.load_seed(k.SEED_PATH)
    assert data["count"] == len(data["keywords"]) == 61
    assert len(seed) == 60
    assert seed["サンプルキーワード 22"] == 57


def test_shared_credentials_follow_shaman_resolution():
    w = json.loads(SINGLE.read_text())
    creds = OTHER_CREDENTIALS + [
        dict(type="postgres", name="ARBW / Postgres", id="pg"),
        dict(type="googleApi", name="Google Sheets account", id="sheets"),
        dict(type="googlePalmApi", name="Google Gemini API", id="gemini"),
    ]
    hook = {"id": "run", "name": "ARBW / Run Webhook"}
    def prepare():
        return {n["name"]: n for n in d.prepare_single(w, creds, hook)["nodes"]}
    assert prepare()["Gemini generateContent"]["credentials"]["googlePalmApi"] == {
        "id": "gemini", "name": "Google Gemini API"}
    creds.append(dict(type="googlePalmApi", name="Unrelated account", id="other"))
    with pytest.raises(RuntimeError):
        prepare()
    creds.append(dict(type="googlePalmApi", name="Gemini API", id="named"))
    assert prepare()["Gemini generateContent"]["credentials"]["googlePalmApi"]["id"] == "named"


def test_credential_resolution_logs_names_only(monkeypatch, capsys):
    entries = [
        dict(type="googleApi", name="Sheets fixture", id="hidden-id-1"),
        dict(type="googlePalmApi", name="Gemini API", id="hidden-id-2"),
        dict(type="googlePalmApi", name="Other Gemini", id="hidden-id-3"),
    ]
    class Fake:
        def __init__(self, key): pass
        def all(self, resource):
            return entries if resource == "credentials" else []
    monkeypatch.setattr(d, "N8n", Fake)
    monkeypatch.setattr(d, "verify_runner", lambda: None)
    def stop(*args):
        raise RuntimeError("STOP_BEFORE_MUTATION")
    # The credential checks run first (#161 review B1); stop right after them.
    monkeypatch.setenv("ARBW_RUN_WEBHOOK_TOKEN", "fixture")
    monkeypatch.setattr(d, "choose_postgres_named", lambda *args: None)
    monkeypatch.setattr(d, "choose_header_named", lambda *args: None)
    monkeypatch.setattr(d, "with_pending", stop)
    with pytest.raises(RuntimeError, match="STOP_BEFORE_MUTATION"):
        d.main()
    captured = capsys.readouterr().out
    assert captured.splitlines() == [
        "ARBW_N8N_CREDENTIAL_RESOLVED type=googleApi name=Sheets fixture",
        "ARBW_N8N_CREDENTIAL_RESOLVED type=googlePalmApi name=Gemini API",
    ]
    assert "hidden-id" not in captured
    entries[1]["name"] = "Different Gemini"
    with pytest.raises(RuntimeError) as exc:
        d.main()
    assert "Different Gemini" in str(exc.value) and "Other Gemini" in str(exc.value)
    assert "hidden-id" not in str(exc.value)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("length,expected", [(12001, 12001), (100000, 100000), (100001, 100000)])
def test_extraction_body_limit_and_title_instruction(monkeypatch, length, expected):
    job = k.Job(False)
    key = ("site-a.example", "1")
    article = dict(keyword=None, keyword_source=None, title="fixture", url="https://example.invalid/1")
    monkeypatch.setenv("ARBW_RUN_WEBHOOK_TOKEN", "fixture")
    class Fake:
        def __init__(self, key): pass
        def all(self, kind):
            return [dict(type="httpHeaderAuth", name="ARBW / Search Caller", id="caller")]
        def request(self, *args): pass
    monkeypatch.setattr(k, "N8n", Fake)
    monkeypatch.setattr(job, "get_articles", lambda: {key: article})
    monkeypatch.setattr(job, "worker", lambda op, **kwargs: dict(rows=[]))
    monkeypatch.setattr(job, "body", lambda key: dict(title="fixture", body="あ"*length, content_sha256="0"*64))
    def llm(instruction, data):
        assert instruction.startswith("主キーワードは原則としてタイトルに含まれる語から組み立てる。本文は補助")
        assert len(data["excerpt"]) == expected
        raise k.Invalid("TEST_STOP")
    monkeypatch.setattr(job, "llm", llm)
    job.run()
    assert job.reasons["body_truncated"] == int(length > k.BODY_MAX)
    assert job.reasons["extract_invalid"] == 1


def test_oversize_prompt_is_per_article_invalid_before_paid_call(monkeypatch):
    job = k.Job(True)
    monkeypatch.setattr(job, "worker", lambda *a, **kw: pytest.fail("must not call worker"))
    with pytest.raises(k.Invalid, match="PROMPT_TOO_LONG"):
        job.llm("fixture", {"excerpt": "😀"*100000})
    assert job.reasons["prompt_too_long"] == 1


def test_seed_match_evidence_contains_selected_row(monkeypatch):
    job = k.Job(True)
    key = ("site-a.example", "12")
    article = dict(keyword=None, keyword_source=None, title="fixture", url="https://example.invalid/12")
    monkeypatch.setenv("ARBW_RUN_WEBHOOK_TOKEN", "fixture")
    class Fake:
        def __init__(self, key): pass
        def all(self, kind):
            return [dict(type="httpHeaderAuth", name="ARBW / Search Caller", id="caller")]
        def request(self, *args): pass
    monkeypatch.setattr(k, "N8n", Fake)
    monkeypatch.setattr(job, "get_articles", lambda: {key: article})
    monkeypatch.setattr(k, "load_seed", lambda path: {"candidate": 57})
    monkeypatch.setattr(job, "search", lambda kw: [
        dict(rank=1, article_id="12", url=article["url"], title="fixture", excerpt="fixture")])
    monkeypatch.setattr(job, "llm", lambda *args: (dict(ids=["12"]), {}))
    monkeypatch.setattr(job, "body", lambda key: dict(title="fixture", content_sha256="0"*64))
    calls = []
    def worker(op, **kwargs):
        calls.append(op)
        if op == "queue":
            return dict(rows=[])
        assert op == "insert"
        payload = kwargs["payload"]
        assert payload["source"] == "kw_file_llm"
        assert payload["evidence"]["seed"] == {"file": k.SEED_PATH.name, "row": 57}
        article["keyword_source"] = "kw_file_llm"
        return dict(inserted=1)
    monkeypatch.setattr(job, "worker", worker)
    job.run()
    assert job.summary["result"] == "success"
    assert calls == ["queue", "insert"]


def test_incremental_skips_seed(monkeypatch):
    job = k.Job(False)
    monkeypatch.setenv("ARBW_RUN_WEBHOOK_TOKEN", "fixture")
    class Fake:
        def __init__(self, key): pass
        def all(self, kind):
            return [dict(type="httpHeaderAuth", name="ARBW / Search Caller", id="caller")]
        def request(self, *args): pass
    monkeypatch.setattr(k, "N8n", Fake)
    monkeypatch.setattr(k, "load_seed", lambda path: pytest.fail("incremental must not read seed"))
    monkeypatch.setattr(job, "get_articles", lambda: {
        ("site-a.example", "1"): dict(keyword="registered", keyword_source="shaman_queue")})
    def worker(op, **kwargs):
        assert op == "queue"
        return dict(rows=[])
    monkeypatch.setattr(job, "worker", worker)
    job.run()
    assert job.summary["result"] == "success"


def test_http_failure_preserves_status_and_bounded_body(monkeypatch):
    import io
    import urllib.error
    def fail(*args, **kwargs):
        raise urllib.error.HTTPError("http://localhost", 502, "Bad gateway", {},
                                     io.BytesIO(("あ"*1001).encode("utf-8")))
    monkeypatch.setattr(k.urllib.request, "urlopen", fail)
    with pytest.raises(k.HttpFailure) as exc:
        k.request("fixture", {}, "X-Test", "fixture")
    assert str(exc.value) == "HTTP_FAILED"
    assert exc.value.detail == {"status": 502, "body": "あ"*1000}


def test_http_error_detail_written_to_artifact(monkeypatch):
    def fail(job):
        job.stage = "MATCH"
        raise k.HttpFailure(500, "fixture message")
    monkeypatch.setattr(k.Job, "run", fail)
    artifacts = []
    with pytest.raises(RuntimeError, match="A02_INCOMPLETE"):
        k.execute(artifacts.append)
    assert artifacts[0]["error"] == "HTTP_FAILED"
    assert artifacts[0]["stage"] == "MATCH"
    assert artifacts[0]["error_detail"] == {"status": 500, "body": "fixture message"}


def test_insert_updates_source_counts(monkeypatch):
    job = k.Job(True)
    key = ("site-a.example", "1")
    job.articles = {key: dict(keyword=None, keyword_source=None)}
    monkeypatch.setattr(job, "worker", lambda *args, **kwargs: {"inserted": 1})
    job.insert(key, "fixture", "shaman_queue", {})
    assert job.finish()["counts"] == {"shaman_queue": 1}
    assert job.summary["new"] == {"shaman_queue": 1}



def test_the_deployed_workflow_retains_execution_history():
    settings = json.loads(SINGLE.read_text())["settings"]
    assert settings["saveDataSuccessExecution"] == "all"
    assert settings["saveDataErrorExecution"] == "all"
    assert settings.get("saveManualExecutions") is not False
    assert settings.get("saveExecutionProgress") is not False


@pytest.mark.parametrize("available", [True, False])
def test_worker_http_error_adds_nonce_bound_failure(monkeypatch, available):
    job = k.Job(True)
    job.run_token = "fixture"
    seen = {}
    def fail(path, payload, *args):
        assert path == "arbw-keyword-worker"
        assert payload["op"] == "generate"
        seen["nonce"] = payload["nonce"]
        raise k.HttpFailure(500, "Error in workflow")
    def match(api, name, nonce, started, stamped, nonce_in, **kwargs):
        assert name == "ARBW"  # 統合版（#154）の Workflow 名
        assert nonce == seen["nonce"]
        assert kwargs["webhook_node"] == "Keyword Webhook"
        if not available:
            raise RuntimeError("missing execution")
        return {"data": {"resultData": {"runData": {
            "Gemini generateContent": [{"error": {
                "message": "Invalid argument", "description": "Unsupported setting",
                "httpCode": "400", "prompt": "not exported"}}]}}}}
    monkeypatch.setattr(k, "request", fail)
    monkeypatch.setattr(k.diagnostics, "matching_execution", match)
    monkeypatch.setattr(k.Job, "run", lambda self: (
        setattr(self, "run_token", "fixture"), self.worker("generate", prompt="fixture")))
    artifacts = []
    with pytest.raises(RuntimeError, match="A02_INCOMPLETE"):
        k.execute(artifacts.append)
    failure = artifacts[0]["error_detail"]["failures"][0]
    assert artifacts[0]["result"] == "failure"
    if available:
        assert failure == {"node": "Gemini generateContent", "error": {
            "message": "Invalid argument", "description": "Unsupported setting"}, "httpCode": 400}
    else:
        assert failure["error"]["message"] == "ARBW_DIAGNOSTICS_UNAVAILABLE"
