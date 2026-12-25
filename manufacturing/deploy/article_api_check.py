"""Read-only production acceptance for A03/A04; only aggregate evidence leaves Luna.

Uses the existing Search Caller credential rotation convention. Never saves raw
HTTP responses, article content, identifiers, keywords or credentials.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from deploy_arbw_n8n import N8n, choose_header_named

BASE = "http://127.0.0.1:5678/webhook/v1/knowledge/articles"
TIMEOUT = 20
MAX_BYTES = 32 * 1024 * 1024
LIST_KEYS = {"site_id", "wp_post_id", "title", "url", "keyword",
             "keyword_source", "keyword_evidence"}
BODY_KEYS = {"title", "url", "wp_modified_at", "body", "content_sha256"}


class CheckFailed(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise CheckFailed(code)


def call(path, payload, credential, *, media_type="application/json"):
    headers = {"Content-Type": media_type, "Accept": "application/json"}
    if credential is not None:
        headers["Authorization"] = "Bearer " + credential
    req = urllib.request.Request(BASE + path, method="POST",
                                 data=json.dumps(payload).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            raw = res.read(MAX_BYTES + 1)
            require(len(raw) <= MAX_BYTES, "RESPONSE_TOO_LARGE")
            return res.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        # Do not read or disclose any upstream error text, including headers.
        return exc.code, None


def verify_list(payload):
    require(isinstance(payload, dict) and set(payload) == {"result_count", "results"},
            "LIST_SCHEMA")
    rows = payload["results"]
    require(isinstance(rows, list) and type(payload["result_count"]) is int
            and payload["result_count"] == len(rows) and len(rows) > 0, "LIST_COUNT")
    seen = set()
    counts = Counter()
    undecided = Counter()
    for row in rows:
        require(isinstance(row, dict) and set(row) == LIST_KEYS, "LIST_ROW_SCHEMA")
        site, ident = row["site_id"], row["wp_post_id"]
        require(isinstance(site, str) and bool(site.strip()) and isinstance(ident, str)
                and re.fullmatch(r"[1-9][0-9]{0,18}", ident) is not None
                and int(ident) <= 9223372036854775807, "LIST_ID")
        require((site, ident) not in seen, "LIST_DUPLICATE")
        seen.add((site, ident))
        require(all(isinstance(row[key], str) and bool(row[key]) for key in ("title", "url")),
                "LIST_METADATA")
        keyword = row["keyword"]
        if keyword is None:
            require(row["keyword_source"] is None and row["keyword_evidence"] is None,
                    "LIST_NULL_KEYWORD")
            undecided[site] += 1
        else:
            require(isinstance(keyword, str) and bool(keyword.strip())
                    and row["keyword_source"] in ("shaman_queue", "kw_file_llm", "llm")
                    and isinstance(row["keyword_evidence"], dict), "LIST_KEYWORD")
        counts[site] += 1
    return rows, counts, undecided


def verify_body(row, payload):
    require(isinstance(payload, dict) and set(payload) == BODY_KEYS, "BODY_SCHEMA")
    require(payload["title"] == row["title"] and payload["url"] == row["url"],
            "BODY_METADATA_MISMATCH")
    require(isinstance(payload["wp_modified_at"], str) and bool(payload["wp_modified_at"]),
            "BODY_MODIFIED_AT")
    require(isinstance(payload["body"], str) and isinstance(payload["content_sha256"], str),
            "BODY_HASH_TYPE")
    require(hashlib.sha256(payload["body"].encode("utf-8")).hexdigest()
            == payload["content_sha256"], "BODY_HASH_MISMATCH")


def check(write_artifact):
    started = time.monotonic()
    summary = {"workflow": "article-api-check", "result": "failure", "checks": {},
               "result_count": 0, "sites": [], "bodies_checked": 0}
    stage = "AUTH_SETUP"
    credential = None
    try:
        client = N8n(os.environ.get("N8N_DEPLOY_API_KEY", ""))
        selected = choose_header_named(client.all("credentials"), "ARBW / Search Caller")
        credential = secrets.token_urlsafe(48)
        client.request("PATCH", "/credentials/" + urllib.parse.quote(selected["id"], safe=""),
                       {"data": {"name": "Authorization", "value": "Bearer " + credential},
                        "isPartialData": True})
        stage = "A03_LIST"
        status, payload = call("", {}, credential)
        require(status == 200, "LIST_HTTP_" + str(status))
        rows, counts, undecided = verify_list(payload)
        # Only approved site names and counts are persisted; unknown sites are
        # grouped without disclosing arbitrary response strings.
        known = ("site-a.example", "site-b.example")
        summary["result_count"] = len(rows)
        summary["sites"] = [{"site_id": site, "article_count": counts[site],
                             "undecided_count": undecided[site]} for site in known]
        summary["other_site_count"] = sum(v for k, v in counts.items() if k not in known)
        summary["checks"]["A03"] = "pass"
        stage = "A04_BODY"
        # Check every listed article; do not return the text or per-article hash.
        for row in rows:
            status, body = call("/body", {"site_id": row["site_id"],
                                          "wp_post_id": row["wp_post_id"]}, credential)
            require(status == 200, "BODY_HTTP_" + str(status))
            verify_body(row, body)
            summary["bodies_checked"] += 1
        summary["checks"]["A04"] = "pass"
        stage = "NEGATIVE"
        for label, path, body, auth, media, accepted in (
            ("list_unauthenticated", "", {}, None, "application/json", (401, 403)),
            ("body_unauthenticated", "/body", {"site_id": rows[0]["site_id"],
                                               "wp_post_id": rows[0]["wp_post_id"]},
             None, "application/json", (401, 403)),
            ("list_invalid", "", {"invalid": True}, credential, "application/json", (400,)),
            ("body_invalid", "/body", {"site_id": "", "wp_post_id": 0},
             credential, "application/json", (400,)),
            ("list_wrong_media", "", {}, credential, "text/plain", (415,)),
            ("body_wrong_media", "/body", {}, credential, "text/plain", (415,)),
            ("body_missing", "/body", {"site_id": "r3-api-check-" + secrets.token_hex(16),
                                       "wp_post_id": "1"}, credential, "application/json", (404,)),
        ):
            status, _ = call(path, body, auth, media_type=media)
            summary["checks"][label] = status
            require(status in accepted, "NEGATIVE_HTTP_" + str(status))
        summary["result"] = "success"
    except CheckFailed as exc:
        summary["error"] = str(exc)
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, OverflowError):
        # No upstream exception text or article details.
        summary["error"] = stage + "_FAILED"
    finally:
        credential = None
        summary["duration_ms"] = round((time.monotonic() - started) * 1000)
        write_artifact(summary)
    if summary["result"] != "success":
        raise RuntimeError("ARBW_ARTICLE_API_CHECK_FAILED; see arbw-run-result artifact")
    print("ARBW_N8N_RUN_OK workflow=article-api-check")
