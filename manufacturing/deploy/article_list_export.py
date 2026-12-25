"""Owner-only A03 export: full JSON artifact, aggregate summary, no DB/LLM writes."""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path

import article_api_check as api

EXPORT = Path("arbw-article-list.json")
SOURCES = ("shaman_queue", "kw_file_llm", "llm", "null")


def export(write_artifact):
    summary = {"workflow": "article-list-export", "result": "failure",
               "result_count": 0, "sites": []}
    stage = "AUTH_SETUP"
    try:
        EXPORT.unlink(missing_ok=True)
        client = api.N8n(os.environ.get("N8N_DEPLOY_API_KEY", ""))
        selected = api.choose_header_named(client.all("credentials"), "ARBW / Search Caller")
        credential = api.secrets.token_urlsafe(48)
        client.request("PATCH", "/credentials/" + api.urllib.parse.quote(selected["id"], safe=""),
                       {"data": {"name": "Authorization", "value": "Bearer " + credential},
                        "isPartialData": True})
        stage = "A03_LIST"
        status, payload = api.call("", {}, credential)
        api.require(status == 200, "LIST_HTTP_" + str(status))
        rows, _, _ = api.verify_list(payload)
        counts = Counter((row["site_id"], row["keyword_source"] or "null") for row in rows)
        sites = sorted({row["site_id"] for row in rows})
        summary["result_count"] = len(rows)
        summary["sites"] = [{"site_id": site, **{source: counts[site, source] for source in SOURCES}}
                            for site in sites]
        stage = "EXPORT"
        EXPORT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary["result"] = "success"
    except api.CheckFailed as exc:
        summary["error"] = str(exc)
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, OverflowError):
        summary["error"] = stage + "_FAILED"
    finally:
        write_artifact(summary)
    if summary["result"] != "success":
        raise RuntimeError("ARBW_ARTICLE_LIST_EXPORT_FAILED; see arbw-run-result artifact")
    print("ARBW_N8N_RUN_OK workflow=article-list-export")
