#!/usr/bin/env python3
"""One-shot deletion of the six ARBW workflows that the single ARBW workflow replaced (#154).

Two phases, run as separate Actions steps with the Artifact upload between them:

  --phase backup  read-only checks, then write the six definitions and a manifest
                  (sha256 of each file). Never deletes.
  --phase delete  runs only after the Artifact upload succeeded. Checks the local backup
                  against the manifest, repeats every check, then deletes each workflow only
                  if it still matches its backup (ID, name, content sha256), is unpublished
                  and has no running/waiting/new execution. Finally re-lists the workflows
                  and records that the six IDs are gone and ARBW is still published.

Only the six (ID, name) pairs below are ever deleted. Nothing else is touched.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse

from deploy_arbw_n8n import CRED_ID, N8n, SINGLE_NAME, verify_runner

BACKUP = Path("arbw-n8n-cleanup")
RESULT = Path("arbw-n8n-cleanup-result")
# The six workflows unpublished by PR #161 (IDs from its deploy log, Actions run 47266028345).
RETIRED = (
    ("cDxgaCR7GiiNhLzY", "ARBW | Multi-site public REST sync"),
    ("3XLzIe49wllZ7vu9", "ARBW | Apply migrations"),
    ("Rpj9z0zHrRob51As", "ARBW | Knowledge search"),
    ("8F8VCP7JvydA0OYD", "ARBW | Article list"),
    ("5ahInZLd9pbpqJRH", "ARBW | Article body"),
    ("bMGd1qk8MvmGLLke", "ARBW | Keyword worker"),
)
UNFINISHED = ("running", "waiting", "new")
BACKUP_KEYS = ("name", "id", "nodes", "connections", "settings")


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def definition(current):
    """The saved form of a workflow; its sha256 is compared before deletion."""
    backup = {key: current.get(key) for key in BACKUP_KEYS}
    data = (json.dumps(backup, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return data, hashlib.sha256(data).hexdigest()


def url(wid):
    return "/workflows/" + urllib.parse.quote(wid, safe="")


def read(client, wid, name):
    current = client.request("GET", url(wid))
    if str(current.get("id") or "") != wid or current.get("name") != name:
        raise RuntimeError("WORKFLOW_CHANGED: " + name)
    return current


def check_no_unfinished(client, wid, name):
    for status in UNFINISHED:
        page = client.request("GET", "/executions?limit=1&status=" + status +
                              "&workflowId=" + urllib.parse.quote(wid, safe=""))
        rows = page.get("data") if isinstance(page, dict) else None
        if not isinstance(rows, list):
            raise RuntimeError("EXECUTIONS_UNREADABLE: " + name)
        if rows:
            raise RuntimeError("UNFINISHED_EXECUTION: " + name + " " + status)


def check_all(client):
    """Read-only checks of the whole state. Returns (single ID, current six definitions)."""
    flows = client.all("workflows")
    singles = [w for w in flows if w.get("name") == SINGLE_NAME]
    if len(singles) != 1 or not CRED_ID.fullmatch(str(singles[0].get("id") or "")):
        raise RuntimeError("SINGLE_WORKFLOW_NOT_UNIQUE_OR_MISSING")
    single_id = str(singles[0]["id"])
    if not read(client, single_id, SINGLE_NAME).get("active"):
        raise RuntimeError("SINGLE_WORKFLOW_NOT_PUBLISHED")
    current = []
    for wid, name in RETIRED:
        same_name = [w for w in flows if w.get("name") == name]
        same_id = [w for w in flows if str(w.get("id") or "") == wid]
        if len(same_name) != 1 or len(same_id) != 1 or same_name[0] is not same_id[0]:
            raise RuntimeError("TARGET_ID_NAME_MISMATCH: " + name)
        if wid == single_id:
            raise RuntimeError("TARGET_IS_THE_SINGLE_WORKFLOW")
        detail = read(client, wid, name)
        if detail.get("active") is not False:
            raise RuntimeError("TARGET_STILL_PUBLISHED: " + name)
        check_no_unfinished(client, wid, name)
        current.append(detail)
    return single_id, current


def backup(client, directory=BACKUP):
    """Phase 1: checks, then the six definitions and the manifest. Never deletes."""
    single_id, current = check_all(client)
    targets = []
    for (wid, name), detail in zip(RETIRED, current):
        data, digest = definition(detail)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / (wid + ".json")).write_bytes(data)
        targets.append({"id": wid, "name": name, "sha256": digest})
    manifest = {"status": "backed_up", "single": {"id": single_id, "name": SINGLE_NAME},
                "targets": targets}
    write_json(directory / "manifest.json", manifest)
    return manifest


def load_backup(directory):
    """The local backup must be exactly the six pairs, each file matching its sha256."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    targets = manifest.get("targets")
    if manifest.get("status") != "backed_up" or not isinstance(targets, list) or \
            [(t.get("id"), t.get("name")) for t in targets] != list(RETIRED):
        raise RuntimeError("BACKUP_MANIFEST_MISMATCH")
    for t in targets:
        data = (directory / (t["id"] + ".json")).read_bytes()
        if hashlib.sha256(data).hexdigest() != t["sha256"]:
            raise RuntimeError("BACKUP_FILE_MISMATCH: " + t["name"])
        saved = json.loads(data)
        if saved.get("id") != t["id"] or saved.get("name") != t["name"]:
            raise RuntimeError("BACKUP_FILE_MISMATCH: " + t["name"])
    return manifest


def delete(client, artifact_id, directory=BACKUP, result_dir=RESULT):
    """Phase 2: only after the Artifact upload succeeded. Records every step in the result."""
    result = {"status": "checking", "backup_artifact_id": artifact_id,
              "deleted": [], "remaining": [w for w, _n in RETIRED], "after": None}
    write_json(result_dir / "manifest.json", result)
    try:
        if not re.fullmatch(r"[0-9]{1,20}", str(artifact_id or "")):
            raise RuntimeError("BACKUP_ARTIFACT_NOT_CONFIRMED")
        manifest = load_backup(directory)
        single_id, current = check_all(client)
        if single_id != manifest["single"]["id"]:
            raise RuntimeError("SINGLE_WORKFLOW_CHANGED")
        for t, detail in zip(manifest["targets"], current):
            if definition(detail)[1] != t["sha256"]:
                raise RuntimeError("TARGET_CHANGED_SINCE_BACKUP: " + t["name"])
        result["status"] = "deleting"
        write_json(result_dir / "manifest.json", result)
        for t in manifest["targets"]:
            detail = read(client, t["id"], t["name"])
            if detail.get("active") is not False:
                raise RuntimeError("TARGET_STILL_PUBLISHED: " + t["name"])
            if definition(detail)[1] != t["sha256"]:
                raise RuntimeError("TARGET_CHANGED_SINCE_BACKUP: " + t["name"])
            check_no_unfinished(client, t["id"], t["name"])
            client.request("DELETE", url(t["id"]))
            result["deleted"].append({"id": t["id"], "name": t["name"]})
            result["remaining"].remove(t["id"])
            write_json(result_dir / "manifest.json", result)
        flows = client.all("workflows")
        left = sorted({str(w.get("id") or "") for w in flows} & {w for w, _n in RETIRED})
        single = read(client, single_id, SINGLE_NAME)
        result["after"] = {"retired_ids_left": left, "single_published": bool(single.get("active"))}
        if left or not single.get("active"):
            raise RuntimeError("AFTER_DELETE_CHECK_FAILED")
        result["status"] = "success"
        write_json(result_dir / "manifest.json", result)
    except Exception:
        result["status"] = "failure"
        write_json(result_dir / "manifest.json", result)
        raise
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("backup", "delete"), required=True)
    phase = parser.parse_args().phase
    verify_runner()
    if (os.environ.get("ARBW_CLEANUP_PR_NUMBER") !=
            os.environ.get("ARBW_GITHUB_PR_NUMBER") or
            os.environ.get("ARBW_GITHUB_PR_MERGED") != "true" or
            not os.environ.get("ARBW_CLEANUP_PR_NUMBER")):
        raise RuntimeError("CLEANUP_ONE_SHOT_GUARD")
    client = N8n(os.environ.get("N8N_DEPLOY_API_KEY", ""))
    if phase == "backup":
        backup(client)
    else:
        delete(client, os.environ.get("ARBW_BACKUP_ARTIFACT_ID", ""))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, KeyError, ValueError, TypeError) as error:
        print("ARBW_N8N_CLEANUP_NG: " + str(error), file=sys.stderr)
        sys.exit(1)
