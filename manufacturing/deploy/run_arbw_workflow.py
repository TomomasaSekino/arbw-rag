#!/usr/bin/env python3
"""GitHub Actionsから認証付きWebhookでARBWを実行し、失敗時はnonceで実行を診断する。"""
from __future__ import annotations

import argparse
from datetime import datetime, time, timezone, timedelta
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time as clock
import urllib.error
import urllib.parse
import urllib.request
import uuid

from deploy_arbw_n8n import N8n, choose_header_named, target
import sync_diagnostics as diagnostics

JST = timezone(timedelta(hours=9))
API = "http://127.0.0.1:5678/api/v1"
WEBHOOK_BASE = "http://127.0.0.1:5678/webhook/"
HEADER = "X-ARBW-Run-Token"
RUNNABLE_WORKFLOWS = ("sync", "migrate", "search-check", "article-api-check", "article-list-export", "keyword-register", "keyword-register-incremental")
TIMEOUTS = {"sync": 3600, "migrate": 3600}
RESULT = Path("arbw-run-result.json")
SEARCH_URL = "http://127.0.0.1:5678/webhook/v1/knowledge/search"
SEARCH_TIMEOUT = 10
SECRET_PATTERNS = (
    re.compile(r"((?:Bearer|Basic|Token)\s+)[^\s\"',}]+", re.I),
    re.compile(r"((?:[?&]|\b)(?:key|api_?key|token|password|secret)=)[^&\s\"',}]+", re.I),
    re.compile(r"((?:authorization|x-n8n-api-key|x-arbw-run-token|x-goog-api-key|api[-_]?key|password|token)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+", re.I),
    re.compile(r"(?<![\w-])()(?:AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,})"),
)


def redact(value):
    message = str(value)
    for key in ("N8N_DEPLOY_API_KEY", "N8N_ARBW_API_KEY", "ARBW_RUN_WEBHOOK_TOKEN"):
        secret = os.environ.get(key, "")
        if len(secret) >= 6:
            message = message.replace(secret, "***")
    for pattern in SECRET_PATTERNS:
        message = pattern.sub(lambda m: m.group(1) + "***", message)
    return message


def verify():
    if os.environ.get("RUNNER_NAME") != "luna-arbw-host" or os.geteuid() == 0:
        raise RuntimeError("luna-arbw-hostのroot以外のrunnerのみ実行できます")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER")
    same_owner = bool(owner and
                      os.environ.get("GITHUB_ACTOR") == owner and
                      os.environ.get("GITHUB_TRIGGERING_ACTOR") == owner)
    main = os.environ.get("GITHUB_REF") == "refs/heads/main"
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    # issue_comment callers are additionally checked at the Actions job
    # boundary (OWNER, repository owner login and accepted command).
    comment = (
        os.environ.get("GITHUB_EVENT_NAME") == "issue_comment"
        and os.environ.get("GITHUB_EVENT_ACTION") == "created"
        and os.environ.get("ARBW_COMMENT_AUTHORIZED") == "true"
    )
    # One-shot owner-approved post-merge operations: PR #128, #148, #149 or #161 (#154 switch).
    # Both PR numbers must match; unrelated merges remain unauthorized.
    repair = (
        os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
        and os.environ.get("GITHUB_EVENT_ACTION") == "closed"
        and os.environ.get("ARBW_OWNER_MERGE_APPROVED") == "true"
        and os.environ.get("ARBW_POST_MERGE_PR") in ("128", "148", "149", "161")
        and os.environ.get("ARBW_GITHUB_PR_NUMBER") == os.environ.get("ARBW_POST_MERGE_PR")
        and os.environ.get("ARBW_GITHUB_PR_MERGED") == "true"
    )
    if not (same_owner and main and (manual or comment or repair)):
        raise RuntimeError("オーナーのmain手動実行・承認済みコメント・PR128・PR148・PR149・PR161マージ後のみ許可します")


def forbidden_now(now):
    minute = now.hour * 60 + now.minute
    return any(h * 60 + 20 <= minute <= h * 60 + 35 for h in (7, 12, 19))


def api(path):
    key = os.environ.get("N8N_DEPLOY_API_KEY", "")
    if not key:
        raise RuntimeError("N8N_DEPLOY_API_KEYが未登録のため実行履歴を確認できません")
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/json", "X-N8N-API-KEY": key,
    })
    with urllib.request.urlopen(req, timeout=25) as res:
        return json.loads(res.read())


def stamped(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def nonce_in(execution, webhook_node):
    runs = (((execution.get("data") or {}).get("resultData") or {}).get("runData") or {}).get(webhook_node) or []
    try:
        return runs[0]["data"]["main"][0][0]["json"]["body"]["nonce"]
    except (IndexError, KeyError, TypeError, AttributeError):
        return None



def safe_sync_artifact(nonce, started, parsed=None, webhook_error=None):
    """Always write safe diagnostics before reporting a sync failure."""
    if isinstance(parsed, list) and len(parsed) == 1:
        parsed = parsed[0]
    summary = parsed if isinstance(parsed, dict) else {}
    execution = None
    unavailable = False
    try:
        execution = diagnostics.matching_execution(
            api, target("sync")[0], nonce, started, stamped, nonce_in)
    except (RuntimeError, urllib.error.URLError, TimeoutError,
            OSError, TypeError, ValueError, KeyError):
        unavailable = True
    result = diagnostics.make_result(summary, execution, webhook_error, unavailable)
    write_artifact(result)
    if diagnostics.should_fail(result, bool(webhook_error), unavailable):
        raise RuntimeError("ARBW_SYNC_FAILED; see arbw-run-result artifact")


def direct_search_check(query):
    """Run a single direct localhost search after rotating the n8n Header Auth.

    Query and token stay in memory. Never log raw upstream exceptions or
    response bodies. A safe, bounded artifact is written for every HTTP result.
    """
    if not isinstance(query, str) or not query.strip():
        raise RuntimeError("search-checkには検証用queryが必要です")
    query = query.strip()
    token = secrets.token_urlsafe(48)
    started = clock.monotonic()
    status = 0
    error_code = None
    response = None
    try:
        client = N8n(os.environ.get("N8N_DEPLOY_API_KEY", ""))
        entries = client.all("credentials")
        same_name = [entry for entry in entries
                     if entry.get("name") == "ARBW / Search Caller"]
        if len(same_name) != 1 or same_name[0].get("type") != "httpHeaderAuth":
            raise RuntimeError("Search Caller Credential missing or duplicated")
        credential = choose_header_named(entries, "ARBW / Search Caller")
        # The only state-changing API call before search. Do not POST on failure.
        client.request("PATCH", "/credentials/" +
                       urllib.parse.quote(credential["id"], safe=""), {
                           "data": {"name": "Authorization",
                                    "value": "Bearer " + token},
                           "isPartialData": True,
                       })
        request_id = str(uuid.uuid4())
        req = urllib.request.Request(
            SEARCH_URL, method="POST",
            data=json.dumps({"query": query}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Accept": "application/json",
                     "Authorization": "Bearer " + token,
                     "X-Request-ID": request_id},
        )
        try:
            with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT) as res:
                status = res.status
                raw = res.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            # HTTP error bodies can contain request content: discard them.
            raw = b""
            error_code = "ARBW_SEARCH_HTTP_" + str(status)
        except (urllib.error.URLError, TimeoutError, OSError):
            error_code = "ARBW_SEARCH_TIMEOUT_OR_NETWORK_ERROR"
            raw = b""
        if raw:
            try:
                response = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                error_code = "ARBW_SEARCH_RESPONSE_INVALID"
    except (RuntimeError, urllib.error.URLError, TimeoutError, OSError,
            ValueError, KeyError, TypeError):
        # No upstream message is copied: it may include credential data.
        error_code = "ARBW_SEARCH_AUTH_SETUP_FAILED"
    finally:
        token = None

    elapsed = max(0, round((clock.monotonic() - started) * 1000))
    result = {"status": status, "request_id": None,
              "result_count": 0, "results": [], "duration_ms": elapsed}
    if status == 200 and isinstance(response, dict):
        def safe_string(value, limit):
            if not isinstance(value, str):
                return ""
            # Remove the submitted query and known secret-shaped text from
            # any title, URL or identifier returned by the search endpoint.
            value = diagnostics.safe_text(value).replace(query, "***")
            return value[:limit]

        items = response.get("results")
        count = response.get("result_count")
        rid = response.get("request_id")
        if (isinstance(items, list) and type(count) is int and
                count == len(items) and 0 <= count <= 5 and
                isinstance(rid, str) and
                re.fullmatch(r"[0-9a-fA-F-]{36}", rid) is not None):
            cleaned = []
            for index, item in enumerate(items, 1):
                if (not isinstance(item, dict) or
                        type(item.get("rank")) is not int or
                        item["rank"] != index):
                    error_code = "ARBW_SEARCH_RESULTS_INVALID"
                    break
                cleaned.append({
                    "rank": item["rank"],
                    "article_id": safe_string(item.get("article_id"), 128),
                    "chunk_index": item["chunk_index"]
                        if type(item.get("chunk_index")) is int else None,
                    "url": safe_string(item.get("url"), 500),
                    "title": safe_string(item.get("title"), 500),
                })
            if not error_code:
                result.update(request_id=rid, result_count=count,
                              results=cleaned)
        else:
            error_code = "ARBW_SEARCH_RESULTS_INVALID"
    elif status == 200:
        error_code = "ARBW_SEARCH_RESPONSE_INVALID"

    if status != 200 and error_code is None:
        error_code = "ARBW_SEARCH_HTTP_" + str(status)
    if result["result_count"] == 0 and error_code is None:
        error_code = "ARBW_SEARCH_ZERO_RESULTS"
    if error_code:
        result["error"] = error_code[:200]
    write_artifact(result)
    if error_code or status != 200:
        raise RuntimeError("ARBW_SEARCH_CHECK_FAILED; see arbw-run-result artifact")
    print("ARBW_N8N_RUN_OK workflow=search-check result=%s" % RESULT)


def save_webhook_error(mode, nonce, started, code, query=None):
    """A non-2xx response must still leave a sanitized artifact."""
    if mode == "sync":
        safe_sync_artifact(nonce, started, webhook_error=code)
    else:
        write_artifact({"workflow": mode, "failures": [
            diagnostics.record("Webhook", 0, {"message": code})]})
    raise RuntimeError(code)

def write_artifact(value):
    # 成功時のみレスポンスJSONを保存。本文はログへ出さない。
    RESULT.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(mode, query=None):
    if mode not in RUNNABLE_WORKFLOWS:
        raise RuntimeError("workflow入力が不正です")
    verify()
    if (os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
            and os.environ.get("ARBW_POST_MERGE_PR") in ("148", "149", "161")
            and mode != "migrate"):
        raise RuntimeError("PR148/PR149/PR161マージ後はmigrationのみ許可します")
    now = datetime.now(JST)
    if forbidden_now(now):
        message = "ASFNPS投稿時間帯のため実行を拒否しました（JST 07:20-07:35 / 12:20-12:35 / 19:20-19:35）"
        write_artifact({"workflow": mode, "result": "failure", "message": message})
        raise RuntimeError(message)
    if mode == "search-check":
        direct_search_check(query)
        return
    if mode == "article-api-check":
        from article_api_check import check
        check(write_artifact)
        return
    if mode == "article-list-export":
        from article_list_export import export
        export(write_artifact)
        return
    if mode in ("keyword-register", "keyword-register-incremental"):
        from keyword_registration import execute
        execute(write_artifact, initial=(mode == "keyword-register"))
        return
    token = os.environ.get("ARBW_RUN_WEBHOOK_TOKEN", "")
    if not token:
        raise RuntimeError("ARBW_RUN_WEBHOOK_TOKENが未登録です")
    _name, path = target(mode)
    nonce = uuid.uuid4().hex
    body = {"source": "github-actions", "workflow": mode, "nonce": nonce}
    req = urllib.request.Request(
        WEBHOOK_BASE + path,
        method="POST",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json", HEADER: token},
    )
    started = clock.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUTS[mode]) as res:
            raw = res.read()
    except urllib.error.HTTPError as exc:
        save_webhook_error(mode, nonce, started,
                           "ARBW_WEBHOOK_HTTP_" + str(exc.code))
    except (urllib.error.URLError, TimeoutError, OSError):
        save_webhook_error(mode, nonce, started, "ARBW_WEBHOOK_NO_RESPONSE")
    try:
        parsed = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        save_webhook_error(mode, nonce, started, "ARBW_WEBHOOK_JSON_INVALID")
    if not isinstance(parsed, (dict, list)) or (
            isinstance(parsed, list) and not parsed):
        save_webhook_error(mode, nonce, started, "ARBW_WEBHOOK_RESPONSE_EMPTY")
    if mode == "sync":
        safe_sync_artifact(nonce, started, parsed=parsed)
    else:
        write_artifact(parsed)
    print("ARBW_N8N_RUN_OK workflow=%s result=%s" % (mode, RESULT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workflow", choices=RUNNABLE_WORKFLOWS, required=True)
    parser.add_argument("--query", default=None)
    args = parser.parse_args()
    try:
        if args.workflow == "search-check":
            run(args.workflow, query=args.query)
        else:
            run(args.workflow)
    except (RuntimeError, OSError, ValueError) as exc:
        message = redact(exc)
        # Existing sync diagnostics are retained rather than overwritten.
        if not RESULT.exists():
            write_artifact({"workflow": args.workflow, "result": "failure",
                            "message": message})
        print("ARBW_N8N_RUN_NG: " + message, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
