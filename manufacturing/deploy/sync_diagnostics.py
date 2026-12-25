"""Safe, nonce-bound n8n execution diagnostics for ARBW Actions.

Only explicit scalar identifiers and redacted error text leave the runner.
"""
from __future__ import annotations

import os
import re
import time
import urllib.parse

ID = re.compile(r"[1-9][0-9]*\Z")
SITE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
UUID = re.compile(r"[a-fA-F0-9-]{36}\Z")
SECRET_SHAPE = re.compile(
    r"(?i)(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"AIza[A-Za-z0-9_-]{20,}|[A-Za-z0-9+/]{48,}={0,2})"
)
AUTH_HEADER = re.compile(r"(?i)\b(authorization\s*:\s*)(?:bearer|basic|token)\s+\S+")
AUTH_VALUE = re.compile(r"(?i)\b(bearer|authorization:?)\s+(\S+)")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
SAFE_CHARS = re.compile(r"[\w\s.,:;()\[\]{}=+?!/@#%&*\-]*\Z", re.UNICODE)
CODES = re.compile(r"ARBW_(?:INVENTORY|CANDIDATES)_[A-Z_]{1,64}\Z")



def safe_text(value):
    """Mask only secret substrings; preserve actionable validation messages."""
    if not isinstance(value, str):
        return ""
    for key in ("N8N_DEPLOY_API_KEY", "N8N_ARBW_API_KEY",
                "ARBW_RUN_WEBHOOK_TOKEN"):
        secret = os.environ.get(key, "")
        if secret:
            value = value.replace(secret, "***")
    value = SECRET_SHAPE.sub("***", value)

    def mask_auth(match):
        # "Authorization failed" is an error description, not a credential.
        # Mask actual header values and Bearer token values only.
        key, word = match.group(1), match.group(2)
        if (key.lower().startswith("authorization") and
                word.lower().rstrip(".,:;") in {
                    "failed", "failure", "denied", "error", "missing",
                    "required", "invalid", "rejected", "unsuccessful"
                }):
            return match.group(0)
        return key + " ***"

    value = AUTH_HEADER.sub(lambda match: match.group(1) + "***", value)
    value = AUTH_VALUE.sub(mask_auth, value)
    value = CONTROL.sub(" ", value)
    return value[:500]


def safe_node(value):
    if not isinstance(value, str) or len(value) > 128:
        return "[UNKNOWN]"
    if (not SAFE_CHARS.fullmatch(value) or SECRET_SHAPE.search(value) or
            re.search(r"(?i)(authorization|bearer|password|secret|credential|token)",
                      value)):
        return "[REDACTED]"
    return value or "[UNKNOWN]"


def ident(value, pattern):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        value = str(value)
        return value if pattern.fullmatch(value) else None
    return None


def safe_pg_error(error):
    """Use n8n Postgres failure fields, never its SQL query or query parameters.

    n8n can place the server's message in errorDetails.rawErrorMessage,
    cause.message, a nested error, or the node error's main message.
    """
    if not isinstance(error, dict):
        return "", ""
    candidates = []
    details = error.get("errorDetails")
    if isinstance(details, dict):
        raw = details.get("rawErrorMessage")
        if isinstance(raw, str):
            candidates.append(raw)
        elif isinstance(raw, list):
            candidates.extend(x for x in raw if isinstance(x, str))
        for key in ("message", "description"):
            if isinstance(details.get(key), str):
                candidates.append(details[key])
    for key in ("cause", "originalError", "original", "error"):
        nested = error.get(key)
        if isinstance(nested, dict):
            for k in ("message", "detail", "hint", "description"):
                if isinstance(nested.get(k), str):
                    candidates.append(nested[k])
        elif isinstance(nested, str):
            candidates.append(nested)
    if isinstance(error.get("message"), str):
        candidates.append(error["message"])
    if isinstance(error.get("description"), str):
        candidates.append(error["description"])
    # Node description is frequently the SQL text. Never export SQL, query
    # parameter arrays, article content or raw API response bodies.
    def usable(value):
        if not isinstance(value, str) or not value.strip():
            return False
        return not re.match(
            r"(?is)^\s*(?:SELECT|INSERT|UPDATE|DELETE|WITH|DO|BEGIN|"
            r"ALTER|CREATE|DROP)\b", value
        )
    clean = [safe_text(x) for x in candidates if usable(x)]
    clean = [x for x in clean if x]
    msg = clean[0] if clean else ""
    desc = clean[1] if len(clean) > 1 else ""
    return msg, desc


def record(node, idx, error=None, item=None):
    error = error if isinstance(error, dict) else {}
    item = item if isinstance(item, dict) else {}
    data = item.get("json") if isinstance(item.get("json"), dict) else {}
    def get_id(keys, pattern):
        for obj in (data, item, error):
            for k in keys:
                if k in obj:
                    return ident(obj[k], pattern)
        return None
    http = error.get("httpCode", error.get("statusCode"))
    if isinstance(http, str) and re.fullmatch(r"[1-5][0-9]{2}", http):
        http = int(http)
    if isinstance(http, bool) or not isinstance(http, int) or not 100 <= http <= 599:
        http = None
    message, description = safe_pg_error(error)
    return {
        "node": safe_node(node),
        "run_index": idx,
        "error": {
            "message": message,
            "description": description,
        },
        "httpCode": http,
        "wp_post_id": get_id(("wp_post_id",), ID),
        "site_id": get_id(("site_id", "siteId"), SITE),
    }


def failures(execution):
    res = ((execution.get("data") or {}).get("resultData") or {})
    run_data = res.get("runData") or {}
    result = []
    for node, records in run_data.items():
        if not isinstance(records, list):
            continue
        for index, entry in enumerate(records):
            if not isinstance(entry, dict):
                continue
            error = entry.get("error")
            outputs = ((entry.get("data") or {}).get("main") or [])
            if not isinstance(outputs, list):
                outputs = []
            items = [i for group in outputs if isinstance(group, list)
                     for i in group if isinstance(i, dict)]
            if isinstance(error, dict):
                result.append(record(node, index, error, items[0] if items else {}))
                continue
            # Only error-shaped output-1 items: Switch and Loop branches
            # are never considered failures without an actual error object.
            if len(outputs) > 1 and isinstance(outputs[1], list):
                for item in outputs[1]:
                    if not isinstance(item, dict):
                        continue
                    data = item.get("json") if isinstance(item.get("json"), dict) else {}
                    err = data.get("error") or item.get("error")
                    if isinstance(err, str):
                        err = {"message": err}
                    if isinstance(err, dict):
                        result.append(record(node, index, err, item))
            # Some validation nodes deliberately catch exceptions. Their
            # output only carries an allowlisted diagnostic code.
            for item in outputs[0] if outputs and isinstance(outputs[0], list) else []:
                data = item.get("json") if isinstance(item, dict) else {}
                code = data.get("diagnostic_code") if isinstance(data, dict) else None
                if isinstance(code, str) and CODES.fullmatch(code):
                    result.append(record(node, index, {"message": code}, item))
                elif isinstance(data, dict) and not any(
                        x["node"] == node and x["run_index"] == index for x in result):
                    # A DB function may deliberately return ERROR without
                    # throwing an exception. Site failure is also a handled
                    # result, not an n8n runtime error.
                    if data.get("outcome_code") == "ERROR":
                        result.append(record(node, index, {
                            "message": "ARBW_ARTICLE_ERROR"}, item))
                    elif data.get("result_code") == "FAILURE":
                        result.append(record(node, index, {
                            "message": "ARBW_SITE_FAILURE"}, item))
    top = res.get("error")
    if isinstance(top, dict):
        node = res.get("lastNodeExecuted") or (top.get("node") or {}).get("name") or "Unknown"
        if not any(x["node"] == node for x in result):
            result.append(record(node, max(0, len(run_data.get(node, [])) - 1), top))
    return result


def matching_execution(api, workflow_name, nonce, started, stamped, nonce_in,
                       attempts=5, delay=0.5, webhook_node="ARBW Run Webhook"):
    flows = api("/workflows?limit=100&name=" + urllib.parse.quote(workflow_name)).get("data") or []
    matches = [w for w in flows if w.get("name") == workflow_name]
    if len(matches) != 1:
        raise RuntimeError("ARBW_DIAGNOSTIC_WORKFLOW_NOT_UNIQUE")
    wid = str(matches[0]["id"])
    for attempt in range(attempts):
        recent = api("/executions?limit=100&workflowId=" + urllib.parse.quote(wid)).get("data") or []
        for summary in recent:
            stamp = stamped(summary.get("startedAt"))
            eid = ident(summary.get("id"), ID)
            if eid is None or stamp is None or stamp < started - 60:
                continue
            execution = api("/executions/" + eid + "?includeData=true")
            if (str(execution.get("workflowId")) == wid and
                    nonce_in(execution, webhook_node) == nonce):
                return execution
        if attempt + 1 < attempts:
            time.sleep(delay)
    raise RuntimeError("ARBW_DIAGNOSTIC_EXECUTION_NOT_FOUND")


def make_result(summary, execution, webhook_error=None, diagnostics_error=False):
    summary = summary if isinstance(summary, dict) else {}
    count = summary.get("failure_count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        count = None
    result = {
        "workflow": "sync",
        "processed_count": summary.get("processed_count")
            if isinstance(summary.get("processed_count"), int) else None,
        "success_count": summary.get("success_count")
            if isinstance(summary.get("success_count"), int) else None,
        "failure_count": count,
        "execution_id": [v for v in summary.get("execution_id", [])
                         if isinstance(v, str) and UUID.fullmatch(v)]
            if isinstance(summary.get("execution_id"), list) else [],
        "n8n_execution_id": ident(execution.get("id"), ID) if execution else None,
        "failures": failures(execution) if execution else [],
    }
    if diagnostics_error:
        result["failures"].append(record(
            "n8n API", 0, {"message": "ARBW_DIAGNOSTICS_UNAVAILABLE"}))
    if webhook_error:
        result["failures"].append(record("Webhook", 0, {"message": webhook_error}))
    if (count is None or count > 0) and not result["failures"]:
        result["failures"].append(record(
            "sync result", 0, {"message": "ARBW_FAILURE_DETAILS_UNAVAILABLE"}))
    return result


def should_fail(result, webhook_error=False, diagnostics_error=False):
    return (webhook_error or diagnostics_error or bool(result["failures"]) or
            result["failure_count"] is None or result["failure_count"] > 0)
