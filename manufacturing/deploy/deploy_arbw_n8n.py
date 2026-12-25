#!/usr/bin/env python3
"""オーナーがmainへマージしたARBW Workflowのみを共有n8nへ配備・公開する。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "http://127.0.0.1:5678/api/v1"
WORKFLOW_DIR = Path(__file__).resolve().parents[1] / "n8n"
# 統合版 ARBW（Issue #154）。統合前の6本は n8n から削除済み。
SINGLE_FILE = "arbw/wf_arbw.json"
SINGLE_NAME = "ARBW"
# 統合版の入口。Webhook ノード名 → (Actions の mode, パス, 応答の方式)。
SINGLE_WEBHOOKS = {
    "ARBW Run Webhook": ("sync", "arbw-sync", "lastNode"),
    "Migrate Webhook": ("migrate", "arbw-migrate", "lastNode"),
    "Search Webhook": ("search", "v1/knowledge/search", "responseNode"),
    "Article list Webhook": ("article-list", "v1/knowledge/articles", "responseNode"),
    "Article body Webhook": ("article-body", "v1/knowledge/articles/body", "responseNode"),
    "Keyword Webhook": ("keyword-worker", "arbw-keyword-worker", "lastNode"),
}
WEBHOOK_NAME = "ARBW / Run Webhook"
WEBHOOK_HEADER = "X-ARBW-Run-Token"
WEBHOOK_PLACEHOLDER = "__ENV:ARBW_RUN_WEBHOOK_CREDENTIAL_ID__"
CRED_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
# 比較結果（Issue #113、2026-11-16）による採用モデルの唯一の定義。
# 切替時は provider/model/revision/approved の変更をレビューで確定する。
MODEL_SELECTION = {
    "approved": True, "provider": "voyage", "model": "voyage-4-large",
    "dimensions": 1024, "revision": "2026-11-16",
}
# 設計突合 PR #122 §2(a)〜(g) の非機密SYNC設定値を唯一ここで定義する。
SYNC_CONFIG = {
    "sync_batch_size": 1,
    "candidate_limit": 20,  # 設計側判断（2026-11-17）：全サイト合算で20件
    "chunk_size": 1000,
    "chunk_overlap": 100,
    "max_chunks": 1000,
    "if01_timeout_ms": 30000,
    "if01_retry_count": 0,
    "if02_timeout_ms": 30000,
    "if02_retry_count": 0,
    "if03_timeout_ms": 120000,
    "if03_max_tries": 3,
    "if03_retry_delay_ms": 5000,
    "article_time_budget_ms": 600000,
    "manual_max_run_ms": 3000000,
    "asfnps_blackout_starts_jst": ["07:20", "12:20", "19:20"],
}
EMBEDDING_ENDPOINTS = {
    "voyage": ("https://ai.mongodb.com/v1/embeddings", "httpHeaderAuth"),
}
SEARCH_CONFIG = {"timeout_ms": 1500, "retry": 0, "limit": 5}
MIGRATION_RENDERERS = (
    ("0001_initial_schema", "render_initial_schema"),
    ("0002_candidate_lifecycle", "render_candidate_lifecycle"),
    ("0003_if02_long_lifecycle", "render_if02_lifecycle"),
    ("0004_verified_resume_tx05", "render_resume_tx05"),
    ("0005_tx05_hardening", "render_tx05_hardening"),
    ("0006_tx06_embeddings", "render_tx06_embeddings"),
    ("0007_tx07_publication", "render_tx07_publication"),
    ("0008_tx08_tx09_exclusion", "render_tx08_tx09_exclusion"),
    ("0009_safe_candidate_failure", "render_safe_candidate_failure"),
    ("0010_tx11_successor", "render_tx11_successor"),
    ("0011_multi_site", "render_multi_site"),
    ("0012_retry_public_list", "render_retry_public_list"),
    ("0013_sync_outcome_events", "render_sync_outcome_events"),
    ("0014_tx06_condition_lock", "render_tx06_condition_lock"),
    ("0015_article_keyword", "render_article_keyword"),
    ("0016_article_api", "render_article_api"),
    ("0017_single_workflow", "render_single_workflow"),
)


def verify_runner():
    if os.environ.get("RUNNER_NAME") != "luna-arbw-host" or os.geteuid() == 0:
        raise RuntimeError("ARBW専用luna runner（root以外）でのみ配備できます")
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request" or \
            os.environ.get("GITHUB_EVENT_ACTION") != "closed" or \
            os.environ.get("ARBW_OWNER_MERGE_APPROVED") != "true":
        raise RuntimeError("オーナーのmainマージ確認後にのみ配備できます")


class N8n:
    def __init__(self, key):
        if not key:
            raise RuntimeError("N8N_DEPLOY_API_KEYが未登録です")
        self.key = key

    def request(self, method, path, body=None):
        request = urllib.request.Request(
            API + path, method=method,
            headers={"X-N8N-API-KEY": self.key, "Accept": "application/json"},
        )
        if body is not None:
            request.data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=40) as res:
                raw = res.read()
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            # ヘッダー・応答本文・APIキーはログへ出さない。
            raise RuntimeError(f"n8n API {method} {path.split('?')[0]} HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError("共有n8n API localhost:5678 に接続できません") from None

    def all(self, resource):
        rows, cursor, seen = [], None, set()
        while True:
            qs = "?limit=100" + ("&cursor=" + urllib.parse.quote(cursor) if cursor else "")
            page = self.request("GET", "/" + resource + qs)
            if not isinstance(page.get("data"), list):
                raise RuntimeError(resource + "の一覧取得が失敗しました")
            rows.extend(page["data"])
            cursor = page.get("nextCursor")
            if not cursor:
                return rows
            if cursor in seen:
                raise RuntimeError(resource + "一覧でページング循環を検出")
            seen.add(cursor)


def credential_log_name(name):
    # A credential label is metadata, not its ID or secret value.
    return str(name).replace("\r", "\\r").replace("\n", "\\n")


def choose(entries, credential_type, expected_name, *, optional=False):
    matched = [x for x in entries if x.get("type") == credential_type]
    names = json.dumps(sorted(credential_log_name(x.get("name", "")) for x in matched),
                       ensure_ascii=False)
    if not matched:
        if optional:
            return None
        raise RuntimeError("Credential種別が未登録です: " + credential_type + " names=" + names)
    if len(matched) == 1:
        picked = matched[0]
    else:
        named = [x for x in matched if x.get("name") == expected_name]
        if len(named) != 1:
            raise RuntimeError("Credentialの種類が複数で、一意に選べません: " + credential_type + " names=" + names)
        picked = named[0]
    cid = str(picked.get("id") or "")
    if not CRED_ID.fullmatch(cid):
        raise RuntimeError("Credential ID形式が不正です: " + credential_type)
    return {"id": cid, "name": str(picked["name"])}


def choose_postgres_named(entries, name):
    """同種Credentialが何件あっても、既存の正確な名前だけを参照する。"""
    matches = [x for x in entries if x.get("type") == "postgres" and x.get("name") == name]
    if len(matches) != 1:
        raise RuntimeError("Postgres Credentialを一意に解決できません: " + name)
    cid = str(matches[0].get("id") or "")
    if not CRED_ID.fullmatch(cid):
        raise RuntimeError("Postgres Credential ID形式が不正です")
    return {"id": cid, "name": name}


def choose_header_named(entries, name):
    matched = [x for x in entries if x.get("type") == "httpHeaderAuth" and x.get("name") == name]
    if len(matched) != 1:
        raise RuntimeError("Header Auth Credentialを一意に解決できません: " + name)
    cid = str(matched[0].get("id") or "")
    if not CRED_ID.fullmatch(cid):
        raise RuntimeError("Header Auth Credential ID形式が不正です")
    return {"id": cid, "name": name}


def ensure_search_caller(client, entries):
    """Create the localhost search caller credential once; never expose its token."""
    name = "ARBW / Search Caller"
    matches = [entry for entry in entries if entry.get("name") == name]
    if len(matches) > 1 or (matches and matches[0].get("type") != "httpHeaderAuth"):
        raise RuntimeError("Search Caller Credentialが重複または種別不一致です")
    if matches:
        # Do not rotate or update an existing credential.
        return choose_header_named(entries, name)

    token = secrets.token_urlsafe(32)
    try:
        created = client.request("POST", "/credentials", {
            "name": name,
            "type": "httpHeaderAuth",
            "data": {"name": "Authorization", "value": "Bearer " + token},
        })
    finally:
        token = None
    cid = str(created.get("id") or "")
    if not CRED_ID.fullmatch(cid):
        raise RuntimeError("Search Caller Credential作成結果のID形式が不正です")
    entries.append({"id": cid, "name": name, "type": "httpHeaderAuth"})
    return {"id": cid, "name": name}


def migration_payload():
    """既存rendererのrender()だけを呼び、ファイルやDBにSQLを出力しない。"""
    root = Path(__file__).resolve().parents[1] / "migrations"
    items = []
    for order, (migration_id, module_name) in enumerate(MIGRATION_RENDERERS, 1):
        path = root / (module_name + ".py")
        spec = importlib.util.spec_from_file_location("arbw_" + module_name, path)
        if spec is None or spec.loader is None:
            raise RuntimeError("migration rendererを読み込めません: " + migration_id)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sql = module.render("1024") if order == 1 else module.render()
        if not isinstance(sql, str) or not sql or migration_id not in sql or \
                "BEGIN;" not in sql or "COMMIT;" not in sql or \
                re.search(r"__[A-Z][A-Z_0-9]*__", sql):
            raise RuntimeError("migration SQLレンダリング不正: " + migration_id)
        if order == 1:
            check = "SELECT to_regclass('arbw.schema_migration') IS NOT NULL AS applied;"
        else:
            check = ("SELECT EXISTS (SELECT 1 FROM arbw.schema_migration "
                     "WHERE migration_id='" + migration_id + "') AS applied;")
        items.append({"order": order, "id": migration_id, "sql": sql, "check_sql": check})
    return items


def embedding_condition_sql():
    config = MODEL_SELECTION
    if not config["approved"]:
        return "SELECT NULL::text AS model_id WHERE FALSE;"
    for key in ("provider", "model", "revision"):
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", str(config.get(key) or "")):
            raise RuntimeError("採択モデル設定が不正です: " + key)
    if config["dimensions"] != 1024:
        raise RuntimeError("Embedding次元は1024のみ許可")
    provider, model, revision = (config[k] for k in ("provider", "model", "revision"))
    return (
        "BEGIN; SET LOCAL ROLE db_owner; "
        "DO $arbw_condition$ BEGIN "
        "IF NOT EXISTS (SELECT 1 FROM arbw.embedding_condition WHERE lifecycle_state='ACTIVE') THEN "
        "INSERT INTO arbw.embedding_condition (provider_code,model_id,model_revision,"
        "dimensions,lifecycle_state,activated_at) VALUES "
        f"('{provider}','{model}','{revision}',1024,'ACTIVE',clock_timestamp()); "
        "ELSIF NOT EXISTS (SELECT 1 FROM arbw.embedding_condition "
        "WHERE lifecycle_state='ACTIVE' "
        f"AND provider_code='{provider}' AND model_id='{model}' "
        f"AND model_revision='{revision}' AND dimensions=1024) THEN "
        "RAISE EXCEPTION 'ARBW_EMBEDDING_ACTIVE_CONFLICT'; "
        "END IF; END; $arbw_condition$; COMMIT; "
        "SELECT model_id,dimensions,lifecycle_state FROM arbw.embedding_condition "
        "WHERE lifecycle_state='ACTIVE';"
    )


def webhook_credential(client, entries, token):
    if not token:
        raise RuntimeError("ARBW_RUN_WEBHOOK_TOKENが未登録です")
    same_name = [x for x in entries if x.get("name") == WEBHOOK_NAME]
    if len(same_name) > 1 or (same_name and same_name[0].get("type") != "httpHeaderAuth"):
        raise RuntimeError("ARBW / Run Webhook Credentialが重複または種別不一致です")
    if same_name:
        cid = str(same_name[0].get("id") or "")
        if not CRED_ID.fullmatch(cid):
            raise RuntimeError("Webhook Credential ID形式が不正です")
        client.request("PATCH", "/credentials/" + urllib.parse.quote(cid, safe=""), {
            "data": {"name": WEBHOOK_HEADER, "value": token}, "isPartialData": True,
        })
    else:
        created = client.request("POST", "/credentials", {
            "name": WEBHOOK_NAME, "type": "httpHeaderAuth",
            "data": {"name": WEBHOOK_HEADER, "value": token},
        })
        cid = str(created.get("id") or "")
    if not CRED_ID.fullmatch(cid):
        raise RuntimeError("Webhook Credential ID形式が不正です")
    return {"id": cid, "name": WEBHOOK_NAME}


def target(mode):
    """Actions から呼ぶときの (Workflow 名, Webhook のパス)。"""
    paths = [path for m, path, _response in SINGLE_WEBHOOKS.values() if m == mode]
    if len(paths) != 1:
        raise KeyError(mode)
    return SINGLE_NAME, paths[0]


def validate_sync_config():
    cfg = SYNC_CONFIG
    if cfg["sync_batch_size"] != 1:
        raise RuntimeError("同期並列度は1のみ許可")
    if type(cfg["candidate_limit"]) is not int or not 1 <= cfg["candidate_limit"] <= 50:
        raise RuntimeError("candidate_limitは1以上50以下の整数のみ許可")
    if not (0 <= cfg["chunk_overlap"] < cfg["chunk_size"]):
        raise RuntimeError("chunk設定が不正です")
    if type(cfg["article_time_budget_ms"]) is not int or cfg["article_time_budget_ms"] <= 0:
        raise RuntimeError("article_time_budget_msが不正です")
    if type(cfg["manual_max_run_ms"]) is not int or not 0 < cfg["manual_max_run_ms"] < 3600000:
        raise RuntimeError("manual_max_run_msが不正です")
    starts = cfg["asfnps_blackout_starts_jst"]
    if (not isinstance(starts, list) or len(starts) != 3 or
            not all(isinstance(t, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t) for t in starts) or
            len(set(starts)) != len(starts)):
        raise RuntimeError("ASFNPS禁止帯の形式が不正です")
    return cfg


def check_schedule(data):
    schedules = [n for n in data["nodes"] if n.get("type") == "n8n-nodes-base.scheduleTrigger"]
    if len(schedules) != 1:
        raise RuntimeError("syncのScheduleは1つのみ許可")
    schedule = schedules[0]
    intervals = (schedule.get("parameters") or {}).get("rule", {}).get("interval")
    if (schedule.get("disabled") is True or
            schedule.get("name") != "Daily 01:00 JST" or
            not isinstance(intervals, list) or len(intervals) != 1 or
            intervals[0] != {"field": "cronExpression", "expression": "0 1 * * *"} or
            (data.get("settings") or {}).get("timezone") != "Asia/Tokyo"):
        raise RuntimeError("syncのSchedule設定が未承認です")


def postgres_roles():
    """統合版の Postgres ノードごとの Credential 名（build_wf_arbw.py の POSTGRES_ROLE が唯一の定義）。"""
    path = WORKFLOW_DIR / "arbw" / "build_wf_arbw.py"
    spec = importlib.util.spec_from_file_location("arbw_build_wf_arbw", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("build_wf_arbw.pyを読み込めません")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return dict(module.POSTGRES_ROLE)


def prepare_single(source, entries, run_credential):
    """統合版 wf_arbw.json の配備時の値と Credential を入れて検査する。"""
    if source.get("name") != SINGLE_NAME or not isinstance(source.get("nodes"), list):
        raise RuntimeError("Workflow名前またはノード形式が不正です: " + SINGLE_FILE)
    data = json.loads(json.dumps(source))
    nodes = {}
    for n in data["nodes"]:
        if n.get("name") in nodes:
            raise RuntimeError("ノード名が重複しています: " + str(n.get("name")))
        nodes[n.get("name")] = n
    hooks = {name for name, n in nodes.items() if n.get("type") == "n8n-nodes-base.webhook"}
    if hooks != set(SINGLE_WEBHOOKS):
        raise RuntimeError("Webhookの構成が承認済みのものと違います")
    caller = choose_header_named(entries, "ARBW / Search Caller")
    for name, (_mode, path, response_mode) in SINGLE_WEBHOOKS.items():
        hook = nodes[name]
        p = hook.get("parameters") or {}
        placeholder = ("__ARBW_SEARCH_CALLER_CREDENTIAL_ID__" if response_mode == "responseNode"
                       else WEBHOOK_PLACEHOLDER)
        if (p.get("authentication") != "headerAuth" or p.get("httpMethod") != "POST" or
                p.get("path") != path or p.get("responseMode") != response_mode or
                (response_mode == "lastNode" and p.get("responseData") != "allEntries") or
                (hook.get("credentials") or {}).get("httpHeaderAuth", {}).get("id") != placeholder):
            raise RuntimeError("合言葉を検証しないWebhookは配備禁止です: " + name)
        hook["credentials"]["httpHeaderAuth"] = (dict(caller) if response_mode == "responseNode"
                                                 else dict(run_credential))
    check_schedule(data)
    cfg = validate_sync_config()

    def embed(node_name, values):
        js = nodes[node_name]["parameters"]["jsCode"]
        for marker, value in values.items():
            if js.count(marker) != 1:
                raise RuntimeError("設定の埋込位置が不正です: " + node_name)
            js = js.replace(marker, value)
        nodes[node_name]["parameters"]["jsCode"] = js

    model = json.dumps(MODEL_SELECTION)
    payload = [{**x, "condition_sql": embedding_condition_sql()} for x in migration_payload()]
    embed("Sync sites", {"__ARBW_SYNC_CONFIG__": json.dumps(cfg)})
    embed("Build article", {"__ARBW_MODEL_SELECTION__": model})
    embed("Load reviewed migrations", {
        "__ARBW_MIGRATION_PAYLOAD__": json.dumps(payload, ensure_ascii=False),
        "__ARBW_MODEL_SELECTION__": model})
    embed("Validate search", {"__ARBW_SEARCH_CONFIG__": json.dumps(SEARCH_CONFIG),
                              "__ARBW_MODEL_SELECTION__": model})

    for node_name, timeout_key in (("WP list", "if01_timeout_ms"), ("WP article", "if02_timeout_ms")):
        n = nodes[node_name]
        if n["parameters"]["options"].get("timeout") != "__ARBW_" + timeout_key.upper() + "__":
            raise RuntimeError("HTTP timeout埋込位置不正: " + node_name)
        n["parameters"]["options"]["timeout"] = cfg[timeout_key]
    if cfg["if01_retry_count"] != 0 or cfg["if02_retry_count"] != 0 or \
            nodes["WP list"].get("retryOnFail") or nodes["WP article"].get("retryOnFail"):
        raise RuntimeError("IF-01/IF-02のretryは0採用")

    if MODEL_SELECTION["provider"] != "voyage" or MODEL_SELECTION["dimensions"] != 1024:
        raise RuntimeError("Embeddingのモデル条件が不正です")
    endpoint, kind = EMBEDDING_ENDPOINTS["voyage"]
    voyage = choose_header_named(entries, "ARBW / Voyage")
    n = nodes["Embedding"]
    if (n["parameters"].get("url") != "__ARBW_EMBEDDING_ENDPOINT__" or
            n["parameters"].get("genericAuthType") != kind or
            n["parameters"]["options"].get("timeout") != "__ARBW_IF03_TIMEOUT_MS__" or
            n.get("maxTries") != "__ARBW_IF03_MAX_TRIES__" or
            n.get("waitBetweenTries") != "__ARBW_IF03_RETRY_DELAY_MS__"):
        raise RuntimeError("IF-03 埋込位置不正")
    n["parameters"]["url"] = endpoint
    n["parameters"]["options"]["timeout"] = cfg["if03_timeout_ms"]
    n["maxTries"] = cfg["if03_max_tries"]
    n["waitBetweenTries"] = cfg["if03_retry_delay_ms"]
    n["credentials"] = {kind: dict(voyage)}

    if SEARCH_CONFIG != {"timeout_ms": 1500, "retry": 0, "limit": 5}:
        raise RuntimeError("検索Embeddingの設定が未承認です")
    n = nodes["Query embedding"]
    if (n["parameters"].get("url") != "__ARBW_SEARCH_ENDPOINT__" or
            n["parameters"]["options"].get("timeout") != "__ARBW_SEARCH_TIMEOUT_MS__" or
            n.get("retryOnFail")):
        raise RuntimeError("検索Embedding の埋込位置が不正です")
    n["parameters"]["url"] = endpoint
    n["parameters"]["options"]["timeout"] = SEARCH_CONFIG["timeout_ms"]
    n["credentials"] = {kind: dict(voyage)}

    roles = postgres_roles()
    postgres = {name for name, n in nodes.items() if n.get("type") == "n8n-nodes-base.postgres"}
    if postgres != set(roles):
        raise RuntimeError("Postgresノードとロールの対応が一致しません")
    for name in postgres:
        nodes[name]["credentials"] = {"postgres": choose_postgres_named(entries, roles[name])}

    for n in data["nodes"]:
        if n.get("type") == "n8n-nodes-base.googleSheets":
            n["credentials"] = {"googleApi": choose(entries, "googleApi", "Google / Sheets")}
        elif n.get("type") == "n8n-nodes-base.httpRequest" and \
                (n.get("parameters") or {}).get("nodeCredentialType") == "googlePalmApi":
            n["credentials"] = {"googlePalmApi": choose(entries, "googlePalmApi", "Gemini API")}
    if re.search(r"__(?:ARBW_[A-Z0-9_]+|ENV:[A-Z0-9_]+)__", json.dumps(data, ensure_ascii=False)):
        raise RuntimeError("Workflow埋込設定に未解決のマーカーが残っています")
    return {key: data[key] for key in ("name", "nodes", "connections", "settings")}


def publish(client, entry, existing):
    name = entry["name"]
    matches = [x for x in existing if x.get("name") == name]
    if len(matches) > 1:
        raise RuntimeError("同名Workflowが2件以上あるため停止: " + name)
    if matches:
        wid = str(matches[0].get("id") or "")
        if not CRED_ID.fullmatch(wid):
            raise RuntimeError("Workflow ID形式が不正です")
        endpoint = "/workflows/" + urllib.parse.quote(wid, safe="")
        current = client.request("GET", endpoint)
        if current.get("name") != name:
            raise RuntimeError("更新対象のWorkflow ID/名前不一致")
        client.request("PUT", endpoint + "?publishIfActive=false", entry)
    else:
        new = client.request("POST", "/workflows", entry)
        wid = str(new.get("id") or "")
    if not CRED_ID.fullmatch(wid):
        raise RuntimeError("新規Workflow ID形式が不正です")
    endpoint = "/workflows/" + urllib.parse.quote(wid, safe="")
    saved = client.request("GET", endpoint)
    version = saved.get("versionId")
    if saved.get("name") != name or not isinstance(version, str) or not version:
        raise RuntimeError("保存したWorkflowの読戻しで名前/版が不正です")
    client.request("POST", endpoint + "/publish", {"versionId": version})
    live = client.request("GET", endpoint)
    if not live.get("active") or live.get("activeVersionId") != version:
        raise RuntimeError("Workflow公開確認に失敗: " + name)
    return wid


def check_credentials(entries, token):
    """読み取りだけで Credential を確かめる。作成・更新する2つは、今の状態（重複・種類・ID）を見る。"""
    if not token:
        raise RuntimeError("ARBW_RUN_WEBHOOK_TOKENが未登録です")
    for name in ("ARBW / Search Caller", WEBHOOK_NAME):
        same = [x for x in entries if x.get("name") == name]
        if len(same) > 1 or (same and same[0].get("type") != "httpHeaderAuth"):
            raise RuntimeError(name + " Credentialが重複または種別不一致です")
        if same and not CRED_ID.fullmatch(str(same[0].get("id") or "")):
            raise RuntimeError(name + " Credential ID形式が不正です")
    # Resolve both shared A02 credentials before any credential/workflow mutation.
    shared = [(kind, choose(entries, kind, name)) for kind, name in (
        ("googleApi", "Google / Sheets"), ("googlePalmApi", "Gemini API"))]
    for kind, selected in shared:
        print(f"ARBW_N8N_CREDENTIAL_RESOLVED type={kind} name={credential_log_name(selected['name'])}")
    # Postgres credentials are owner-managed; do not create or change these roles.
    for name in ("ARBW / Postgres Migrator", "ARBW / Postgres", "ARBW / Postgres Search"):
        choose_postgres_named(entries, name)
    choose_header_named(entries, "ARBW / Voyage")


# 検査のときだけ使う仮の Credential（API には送らない）。まだ無い Search Caller と Run Webhook の代わり。
PENDING_CALLER = {"id": "pending-search-caller", "name": "ARBW / Search Caller",
                  "type": "httpHeaderAuth"}
PENDING_HOOK = {"id": "pending-run-webhook", "name": WEBHOOK_NAME}


def with_pending(entries):
    draft = [dict(x) for x in entries]
    if not any(x.get("name") == PENDING_CALLER["name"] for x in draft):
        draft.append(dict(PENDING_CALLER))
    return draft


def check_target(client, existing):
    """公開する統合版を読み取りだけで確かめる：同名が1件以下、ID の形式、読み直した名前。"""
    matches = [x for x in existing if x.get("name") == SINGLE_NAME]
    if len(matches) > 1:
        raise RuntimeError("同名Workflowが2件以上存在: " + SINGLE_NAME)
    if not matches:
        return
    wid = str(matches[0].get("id") or "")
    if not CRED_ID.fullmatch(wid):
        raise RuntimeError("Workflow ID形式が不正です: " + SINGLE_NAME)
    current = client.request("GET", "/workflows/" + urllib.parse.quote(wid, safe=""))
    if str(current.get("id") or "") != wid or current.get("name") != SINGLE_NAME:
        raise RuntimeError("更新対象のWorkflow ID/名前不一致: " + SINGLE_NAME)


def main():
    verify_runner()
    key = os.environ.get("N8N_DEPLOY_API_KEY", "")
    token = os.environ.get("ARBW_RUN_WEBHOOK_TOKEN", "")
    client = N8n(key)
    entries = client.all("credentials")
    existing = client.all("workflows")

    # 1. 読み取りだけの検査。ここで止まれば、Credential も Workflow も何も変えない。
    check_credentials(entries, token)
    source = json.loads((WORKFLOW_DIR / SINGLE_FILE).read_text(encoding="utf-8"))
    prepare_single(source, with_pending(entries), PENDING_HOOK)
    check_target(client, existing)

    # 2. Credential の作成・更新。
    ensure_search_caller(client, entries)
    hook = webhook_credential(client, entries, token)

    # 3. 公開。
    wid = publish(client, prepare_single(source, entries, hook), existing)
    print(f"ARBW_N8N_DEPLOY_OK workflow=arbw id={wid}")
    print("ARBW_N8N_DEPLOY_COMPLETE")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        print("ARBW_N8N_DEPLOY_NG: " + str(exc), file=sys.stderr)
        sys.exit(1)
