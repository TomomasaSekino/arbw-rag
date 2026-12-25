#!/usr/bin/env python3
"""Publish a sanitized one-comment summary after a validated owner request."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_arbw_workflow import redact
from sync_diagnostics import safe_text

FORBIDDEN_KEY = re.compile(
    r"(?i)(?:authorization|credential|password|api.?key|secret|token|headers?)"
)


def sanitize(value):
    if isinstance(value, dict):
        return {
            safe_text(str(k)): sanitize(v)
            for k, v in value.items()
            if not FORBIDDEN_KEY.search(str(k))
        }
    if isinstance(value, list):
        return [sanitize(v) for v in value[:200]]
    if isinstance(value, str):
        return redact(safe_text(value)).replace("`", r"\u0060")
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return "[REDACTED]"


def build_report(workflow, conclusion, run_url, artifact):
    status = "success" if conclusion == "success" else "failure"
    result = sanitize(artifact)
    if workflow == "article-list-export" and status == "success":
        if not isinstance(result, dict) or "result_count" not in result or "sites" not in result:
            if isinstance(result, dict) and result.get("message") == "ARBW_RESULT_ARTIFACT_UNAVAILABLE":
                message = "結果Artifactを取得できませんでした (ARBW_RESULT_ARTIFACT_UNAVAILABLE)"
            else:
                message = "結果Artifactの内容が不正です (ARBW_RESULT_ARTIFACT_INVALID)"
            return (
                f"ARBW n8n Workflow: **{workflow}**\n"
                f"結果: **{status}**\n"
                f"Actions: {run_url}\n"
                f"{message}\n"
            )
        lines = [
            f"ARBW n8n Workflow: **{workflow}**",
            f"結果: **{status}**",
            f"Actions: {run_url}",
            f"全記事数: {result['result_count']}",
            "",
            "| site_id | shaman_queue | kw_file_llm | llm | null |",
            "|---|---:|---:|---:|---:|",
        ]
        for row in result["sites"]:
            site = row["site_id"].replace("|", r"\|").replace("\n", " ")
            lines.append(f"| {site} | {row['shaman_queue']} | {row['kw_file_llm']} | {row['llm']} | {row['null']} |")
        lines.append("\n全件JSON: Artifact `arbw-article-list`")
        return "\n".join(lines) + "\n"
    result_text = json.dumps(result, ensure_ascii=False, indent=2)
    if len(result_text) > 45000:
        result_text = result_text[:45000] + "\n[TRUNCATED; see run artifact]"
    return (
        f"ARBW n8n Workflow: **{workflow}**\n"
        f"結果: **{status}**\n"
        f"Actions: {run_url}\n"
        f"arbw-run-result.json（マスク済み）:\n"
        f"```json\n{result_text}\n```\n"
    )


def main():
    workflow = os.environ["ARBW_WORKFLOW"]
    conclusion = os.environ.get("ARBW_JOB_RESULT", "")
    repository = os.environ["GITHUB_REPOSITORY"]
    run_url = (
        os.environ["GITHUB_SERVER_URL"] + "/" + repository
        + "/actions/runs/" + os.environ["GITHUB_RUN_ID"]
    )
    artifact_file = Path("arbw-run-artifact/arbw-run-result.json")
    artifact = {"workflow": workflow, "message": "ARBW_RESULT_ARTIFACT_UNAVAILABLE"}
    if artifact_file.is_file():
        try:
            artifact = json.loads(artifact_file.read_text(encoding="utf-8"))
        except (ValueError, OSError, UnicodeError):
            artifact = {"workflow": workflow, "message": "ARBW_RESULT_ARTIFACT_INVALID"}
    report = build_report(workflow, conclusion, run_url, artifact)
    path = (
        f"https://api.github.com/repos/{repository}/issues/"
        f"{os.environ['ARBW_ISSUE_NUMBER']}/comments"
    )
    request = urllib.request.Request(
        path,
        data=json.dumps({"body": report}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status != 201:
            raise RuntimeError("ARBW_COMMENT_POST_FAILED")


if __name__ == "__main__":
    main()
