"""Search Caller credential is the only credential created by ARBW deploy."""
import importlib.util
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy" / "deploy_arbw_n8n.py"


def load_deploy():
    spec = importlib.util.spec_from_file_location("search_caller_deploy_test", DEPLOY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class StubClient:
    def __init__(self):
        self.calls = []
        self.posted = None

    def request(self, method, path, body):
        self.calls.append((method, path))
        self.posted = body
        return {"id": "newSearchCallerId"}


def test_creates_once_and_appends_for_later_prepare(monkeypatch, capsys):
    deploy = load_deploy()
    client = StubClient()
    entries = [{"id": "existingPg", "name": "ARBW / Postgres Search", "type": "postgres"}]
    monkeypatch.setattr(deploy.secrets, "token_urlsafe", lambda n: "CONTROLLED_TEST_TOKEN_32")
    result = deploy.ensure_search_caller(client, entries)
    assert client.calls == [("POST", "/credentials")]
    assert client.posted["name"] == "ARBW / Search Caller"
    assert client.posted["type"] == "httpHeaderAuth"
    assert client.posted["data"] == {
        "name": "Authorization", "value": "Bearer " + "CONTROLLED_TEST_TOKEN_32"
    }
    assert result == {"id": "newSearchCallerId", "name": "ARBW / Search Caller"}
    assert deploy.choose_header_named(entries, "ARBW / Search Caller") == result
    captured = capsys.readouterr()
    assert "CONTROLLED_TEST_TOKEN_32" not in (captured.out + captured.err)


def test_existing_caller_is_reused_without_update(monkeypatch):
    deploy = load_deploy()
    client = StubClient()
    entries = [{"id": "oldSearchCaller", "name": "ARBW / Search Caller",
                "type": "httpHeaderAuth"}]
    monkeypatch.setattr(deploy.secrets, "token_urlsafe",
                        lambda n: pytest.fail("must not create or rotate a token"))
    assert deploy.ensure_search_caller(client, entries) == {
        "id": "oldSearchCaller", "name": "ARBW / Search Caller"
    }
    assert client.calls == []
    assert len(entries) == 1


@pytest.mark.parametrize("entries", [
    [{"id": "bad", "name": "ARBW / Search Caller", "type": "postgres"}],
    [{"id": "a", "name": "ARBW / Search Caller", "type": "httpHeaderAuth"},
     {"id": "b", "name": "ARBW / Search Caller", "type": "httpHeaderAuth"}],
    [{"id": "a", "name": "ARBW / Search Caller", "type": "postgres"},
     {"id": "b", "name": "ARBW / Search Caller", "type": "httpHeaderAuth"}],
])
def test_mismatch_or_duplicates_stop_before_creation(monkeypatch, entries):
    deploy = load_deploy()
    client = StubClient()
    monkeypatch.setattr(deploy.secrets, "token_urlsafe",
                        lambda n: pytest.fail("must not make a token"))
    with pytest.raises(RuntimeError, match="重複または種別不一致"):
        deploy.ensure_search_caller(client, entries)
    assert client.calls == []


def test_failed_post_response_does_not_emit_token(monkeypatch, capsys):
    deploy = load_deploy()
    client = StubClient()
    monkeypatch.setattr(deploy.secrets, "token_urlsafe",
                        lambda n: "CONTROLLED_TEST_TOKEN_32")
    client.request = lambda method, path, body: {}
    with pytest.raises(RuntimeError, match="作成結果のID"):
        deploy.ensure_search_caller(client, [])
    captured = capsys.readouterr()
    assert "CONTROLLED_TEST_TOKEN_32" not in (captured.out + captured.err)


def test_main_call_order_and_scope():
    # #161 review B1: every read-only check runs before any credential is created or changed.
    source = DEPLOY.read_text(encoding="utf-8")
    main = source[source.index("def main():"):]
    create = main.index("ensure_search_caller(client, entries)")
    assert main.index("check_credentials(entries, token)") < create
    assert main.index("prepare_single(source, with_pending(entries), PENDING_HOOK)") < create
    assert create < main.index("hook = webhook_credential(client, entries, token)")
    assert 'secrets.token_urlsafe(32)' in source
    assert "ARBW_SEARCH_TOKEN" not in source
