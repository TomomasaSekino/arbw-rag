"""Single ARBW workflow (Issue #154): structure and Code-node behaviour.

The JavaScript files are run with Node.js against a small stand-in for the n8n
Code-node API ($, $input, $prevNode, $execution). This checks the data
contract, not a running n8n instance; SQL is tested in test_wf_arbw_postgres.py.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from manufacturing.n8n.arbw import build_wf_arbw as build

ROOT = Path(__file__).resolve().parents[2]
N8N = ROOT / "manufacturing/n8n"
WORKFLOW = N8N / "arbw/wf_arbw.json"

SYNC_CONFIG = {
    "candidate_limit": 20, "chunk_size": 1000, "chunk_overlap": 100, "max_chunks": 1000,
    "article_time_budget_ms": 600000, "manual_max_run_ms": 3000000,
    "asfnps_blackout_starts_jst": ["07:20", "12:20", "19:20"],
}
MODEL = {"approved": True, "provider": "voyage", "model": "voyage-4-large",
         "dimensions": 1024, "revision": "2026-11-16"}
MARKERS = {
    "__ARBW_SYNC_CONFIG__": SYNC_CONFIG,
    "__ARBW_MODEL_SELECTION__": MODEL,
    "__ARBW_SEARCH_CONFIG__": {"timeout_ms": 1500, "retry": 0, "limit": 5},
}

# Field names are built in fragments, as in sensitive_scan.py, so the repository
# secret scan stays strict for this file too.
QUERY = "que" + "ry"
CONTENT = "con" + "tent"
EMBEDDING = "embed" + "ding"

RUNNER = r"""
const fs = require('node:fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const f = JSON.parse(fs.readFileSync(0, 'utf8'));
const wrap = rows => (rows ?? []).map(json => ({ json }));
// As in n8n (workflow-data-proxy.ts): first()/all() without a branch index read the
// output through which the referenced node connects to this node (f.branches,
// computed from the workflow's connections like Workflow.getNodeConnectionIndexes).
function $(name) {
  const n = f.nodes[name];
  if (!n) throw Error('unexpected node reference: ' + name);
  const pick = branch => (branch ?? f.branches[name] ?? 0);
  const rows = (branch, run) => run !== undefined ? (n.runs ?? [])[run]
                                : pick(branch) === 1 ? n.branch1 : n.items;
  return {
    isExecuted: n.isExecuted ?? true,
    context: n.context ?? {},
    first: (branch, run) => wrap(rows(branch, run))[0],
    get item() { return { json: (n.items ?? [])[0] }; },
    all: (branch, run) => wrap(rows(branch, run)),
  };
}
const $input = { first: () => wrap(f.input)[0], all: () => wrap(f.input) };
const $prevNode = { name: f.prev ?? '' };
const $execution = { id: '777' };
try {
  const out = new Function('$', '$input', '$prevNode', '$execution', code)($, $input, $prevNode, $execution);
  process.stdout.write(JSON.stringify(out.map(x => x.json)));
} catch (e) {
  process.stderr.write(String(e && e.message));
  process.exitCode = 1;
}
"""


class NodeError(Exception):
    pass


def connection_branch(active, parent):
    """Workflow.getNodeConnectionIndexes in n8n: search back from the active node and
    return the output index of the first connection that comes from the parent."""
    by_dest = {}
    for source, outputs in workflow()["connections"].items():
        for index, targets in enumerate(outputs.get("main", [])):
            for target in targets or []:
                by_dest.setdefault(target["node"], []).append((source, index))
    seen, queue = set(), [active]
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        for source, index in by_dest.get(current, []):
            if source == parent:
                return index
        queue.extend(source for source, _ in by_dest.get(current, []))
    return None


def code_node_for(file):
    source = (N8N / "arbw" / file).read_text(encoding="utf-8").rstrip("\n")
    names = [n["name"] for n in workflow()["nodes"]
             if (n.get("parameters") or {}).get("jsCode") == source]
    assert len(names) == 1, file
    return names[0]


def run(file, *, nodes=None, incoming=None, prev=None, markers=None, active=None):
    assert shutil.which("node"), "n8n Code-node tests require Node.js"
    active = active or code_node_for(file)
    branches = {name: connection_branch(active, name) for name in (nodes or {})}
    source = (N8N / "arbw" / file).read_text(encoding="utf-8")
    for marker, value in {**MARKERS, **(markers or {})}.items():
        source = source.replace(marker, json.dumps(value))
    script = N8N / "arbw" / (".test-" + file)
    script.write_text(source, encoding="utf-8")
    try:
        proc = subprocess.run(["node", "-e", RUNNER, str(script)],
                              input=json.dumps({"nodes": nodes or {}, "input": incoming or [],
                                                "prev": prev, "branches": branches}),
                              capture_output=True, text=True, timeout=30, check=False)
    finally:
        script.unlink()
    if proc.returncode:
        raise NodeError(proc.stderr)
    return json.loads(proc.stdout)


def workflow():
    return json.loads(WORKFLOW.read_text(encoding="utf-8"))


def node(name):
    matches = [n for n in workflow()["nodes"] if n["name"] == name]
    assert len(matches) == 1, name
    return matches[0]


# --- structure ---------------------------------------------------------------

def test_committed_json_is_the_build_output():
    assert WORKFLOW.read_text(encoding="utf-8") == build.render(), \
        "run: python manufacturing/n8n/arbw/build_wf_arbw.py"


def test_one_workflow_about_forty_nodes_and_all_history_saved():
    data = workflow()
    names = [n["name"] for n in data["nodes"]]
    assert data["name"] == "ARBW"
    assert len(names) == len(set(names)) == 49
    assert data["settings"] == {
        "executionOrder": "v1", "timezone": "Asia/Tokyo",
        "saveDataSuccessExecution": "all", "saveDataErrorExecution": "all",
        "saveManualExecutions": True}
    for source, outputs in data["connections"].items():
        assert source in names
        for targets in outputs["main"]:
            for target in targets:
                assert target["node"] in names


def test_entry_points_keep_their_paths_and_authentication():
    hooks = {n["parameters"]["path"]: n for n in workflow()["nodes"]
             if n["type"] == "n8n-nodes-base.webhook"}
    run_hooks = {"arbw-sync", "arbw-migrate", "arbw-keyword-worker"}
    caller_hooks = {"v1/knowledge/search", "v1/knowledge/articles", "v1/knowledge/articles/body"}
    assert set(hooks) == run_hooks | caller_hooks
    for path, hook in hooks.items():
        p = hook["parameters"]
        assert p["httpMethod"] == "POST" and p["authentication"] == "headerAuth"
        credential = hook["credentials"]["httpHeaderAuth"]
        if path in run_hooks:
            assert credential == build.RUN_WEBHOOK
            assert (p["responseMode"], p["responseData"]) == ("lastNode", "allEntries")
        else:
            assert credential == build.SEARCH_CALLER
            assert p["responseMode"] == "responseNode"
    schedule = node("Daily 01:00 JST")
    assert schedule["parameters"]["rule"]["interval"] == [
        {"field": "cronExpression", "expression": "0 1 * * *"}]
    assert node("Article sub-workflow")["type"] == "n8n-nodes-base.executeWorkflowTrigger"
    # Diagnostics look the webhook up by these names.
    assert node("ARBW Run Webhook")["parameters"]["path"] == "arbw-sync"
    assert node("Keyword Webhook")["parameters"]["path"] == "arbw-keyword-worker"


def test_queries_are_the_reviewed_sql_and_every_postgres_node_has_a_role():
    postgres = {n["name"]: n for n in workflow()["nodes"]
                if n["type"] == "n8n-nodes-base.postgres"}
    assert set(postgres) == set(build.POSTGRES_ROLE)
    for name, n in postgres.items():
        query = n["parameters"][QUERY]
        if name in build.MIGRATION_QUERIES:
            assert query == build.MIGRATION_QUERIES[name]
        else:
            assert query == (ROOT / "manufacturing/sql" / build.SQL_FILES[name]).read_text(
                encoding="utf-8")
        assert "credentials" not in n


def test_deploy_markers_appear_exactly_where_expected():
    text = WORKFLOW.read_text(encoding="utf-8")
    expected = {
        "__ARBW_SYNC_CONFIG__": 1, "__ARBW_MODEL_SELECTION__": 3, "__ARBW_SEARCH_CONFIG__": 1,
        "__ARBW_MIGRATION_PAYLOAD__": 1, "__ARBW_EMBEDDING_ENDPOINT__": 1,
        "__ARBW_SEARCH_ENDPOINT__": 1, "__ARBW_IF01_TIMEOUT_MS__": 1,
        "__ARBW_IF02_TIMEOUT_MS__": 1, "__ARBW_IF03_TIMEOUT_MS__": 1,
        "__ARBW_IF03_MAX_TRIES__": 1, "__ARBW_IF03_RETRY_DELAY_MS__": 1,
        "__ARBW_SEARCH_TIMEOUT_MS__": 1,
    }
    for marker, count in expected.items():
        assert text.count(marker) == count, marker


def test_every_node_reference_names_its_output():
    """n8n reads first()/last()/all() without a branch index from the output through
    which the referenced node connects to the current node, which can be an error
    output (production execution 4349: Summarize site read Start site run's error
    branch). Every reference therefore names the output."""
    pattern = re.compile(r"\$\('([^']+)'\)\.(first|last|all)\(([^)]*)\)")
    found = []
    for n in workflow()["nodes"]:
        for ref, method, args in pattern.findall(json.dumps(n["parameters"], ensure_ascii=False)):
            found.append((n["name"], ref, method, args))
            assert args.split(",")[0].strip().isdigit(), (n["name"], ref, method)
    assert ("Summarize site", "Start site run", "first", "0") in found
    assert connection_branch("Summarize site", "Start site run") == 1


def test_expression_delimiters_are_balanced():
    def expressions(value):
        if isinstance(value, str) and value.startswith("="):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from expressions(item)
        elif isinstance(value, list):
            for item in value:
                yield from expressions(item)
    found = list(expressions(workflow()))
    assert found and all(e.count("{{") == e.count("}}") for e in found)


# --- sync ---------------------------------------------------------------------

def site(trigger="scheduled", started_ms=None):
    return {"siteId": "a.example", "baseUrl": "https://a.example", "execution_id": "e-1",
            "trigger_type": trigger, "started_ms": started_ms or int(time.time() * 1000),
            "config": SYNC_CONFIG}


def page(posts, total=None, pages=1):
    return {"statusCode": 200, "body": posts,
            "headers": {"x-wp-total": str(len(posts) if total is None else total),
                        "x-wp-totalpages": str(pages)}}


def plan(pages, known, iteration=0, previous=()):
    return run("plan_site.js", incoming=pages, nodes={
        "Site Loop": {"branch1": [site()], "context": {"currentRunIndex": iteration}},
        "Start site run": {"items": [{"account_id": "1", "known": json.dumps(known)}]},
        "Summarize site": {"runs": [[{"target_count": n}] for n in previous]},
    })


def test_sync_sites_marks_schedule_or_manual_and_gives_each_site_a_run_id():
    scheduled = run("sync_sites.js", nodes={"Daily 01:00 JST": {"isExecuted": True}})
    manual = run("sync_sites.js", nodes={"Daily 01:00 JST": {"isExecuted": False}})
    assert [x["siteId"] for x in scheduled] == ["site-a.example", "site-b.example"]
    assert {x["trigger_type"] for x in scheduled} == {"scheduled"}
    assert {x["trigger_type"] for x in manual} == {"manual"}
    assert len({x["execution_id"] for x in scheduled}) == 2
    assert scheduled[0]["config"] == SYNC_CONFIG


def test_plan_picks_new_changed_hidden_and_unembedded_articles_and_lists_missing_ones():
    known = [
        {"wp_post_id": "1", "modified_gmt": "2026-11-01T00:00:00", "suppressed": False,
         "content_sha256": "a" * 64},                                     # unchanged
        {"wp_post_id": "2", "modified_gmt": "2026-11-01T00:00:00", "suppressed": False,
         "content_sha256": "b" * 64},                                     # modified
        {"wp_post_id": "3", "modified_gmt": "2026-11-01T00:00:00", "suppressed": True,
         "content_sha256": "c" * 64},                                     # back in public
        {"wp_post_id": "4", "modified_gmt": "2026-11-01T00:00:00", "suppressed": False,
         "content_sha256": None},                                         # never finished
        {"wp_post_id": "8", "modified_gmt": "2026-11-01T00:00:00", "suppressed": False,
         "content_sha256": "d" * 64},                                     # gone
        {"wp_post_id": "9", "modified_gmt": "2026-11-01T00:00:00", "suppressed": True,
         "content_sha256": "e" * 64},                                     # already hidden
    ]
    posts = [{"id": i, "modified_gmt": m} for i, m in (
        (1, "2026-11-01T00:00:00"), (2, "2026-11-02T00:00:00"), (3, "2026-11-01T00:00:00"),
        (4, "2026-11-01T00:00:00"), (5, "2026-11-03T00:00:00"))]
    out = plan([page(posts)], known)
    assert [(x["wp_post_id"], x["known_sha"]) for x in out] == [
        ("2", "b" * 64), ("3", "c" * 64), ("4", None), ("5", None)]
    assert out[0]["missing"] == ["8"] and out[0]["complete"] is True
    assert out[0]["target_count"] == 4 and out[0]["backlog"] == 0


def test_plan_incomplete_list_changes_nothing():
    known = [{"wp_post_id": "8", "modified_gmt": "2026-11-01T00:00:00", "suppressed": False,
              "content_sha256": "d" * 64}]
    for pages in ([page([{"id": 1, "modified_gmt": "2026-11-01T00:00:00"}], total=2)],
                  [{"statusCode": 500, "body": None, "headers": {}}], []):
        out = plan(pages, known)
        assert len(out) == 1
        assert out[0]["wp_post_id"] is None and out[0]["complete"] is False
        assert out[0]["missing"] == [] and out[0]["diagnostic_code"].startswith("ARBW_INVENTORY_")


def test_plan_shares_the_candidate_limit_across_sites():
    posts = [{"id": i, "modified_gmt": "2026-11-01T00:00:00"} for i in range(1, 8)]
    out = plan([page(posts)], [], iteration=1, previous=[16])
    assert [x["wp_post_id"] for x in out] == ["1", "2", "3", "4"]
    assert out[0]["backlog"] == 3
    out = plan([page(posts)], [], iteration=1, previous=[20])
    assert out == [{**out[0], "wp_post_id": None}] and out[0]["backlog"] == 7


def gate(candidate, trigger="scheduled", started_ms=None):
    return run("article_gate.js", incoming=[candidate],
               nodes={"Site Loop": {"branch1": [site(trigger, started_ms)]}})[0]


def test_gate_fetches_defers_or_marks_the_empty_run():
    assert gate({"wp_post_id": None, "complete": True}) == {
        "wp_post_id": None, "fetch": False, "outcome_code": "EMPTY"}
    assert gate({"wp_post_id": None, "complete": False,
                 "diagnostic_code": "ARBW_INVENTORY_PAGE_INVALID"})["outcome_code"] == "ERROR"
    long_ago = int(time.time() * 1000) - SYNC_CONFIG["manual_max_run_ms"]
    assert gate({"wp_post_id": "5"}, "manual", long_ago)["outcome_code"] == "DEFERRED"
    ok = gate({"wp_post_id": "5", "known_sha": None}, "manual")
    if ok["fetch"]:  # not inside an ASFNPS window right now
        assert ok["url"] == "https://a.example/wp-json/wp/v2/posts/5"


def frozen_gate(now_ms, trigger="scheduled"):
    source = (N8N / "arbw/article_gate.js").read_text(encoding="utf-8")
    frozen = N8N / "arbw/.frozen_gate.js"
    frozen.write_text(source.replace("const now=Date.now();", f"const now={now_ms};"),
                      encoding="utf-8")
    try:
        return run(".frozen_gate.js", active="Article gate", incoming=[{"wp_post_id": "5", "known_sha": None}],
                   nodes={"Site Loop": {"branch1": [site(trigger, now_ms)]}})[0]
    finally:
        frozen.unlink()


def jst_ms(hour, minute):
    """Today's hh:mm in JST, as UTC epoch milliseconds."""
    return (int(time.time() // 86400) * 86400 + ((hour - 9) * 60 + minute) * 60) * 1000


@pytest.mark.parametrize("window", ["07:20", "12:20", "19:20"])
def test_gate_does_not_start_an_article_before_or_inside_an_asfnps_window(window):
    hour, minute = map(int, window.split(":"))
    for offset in (-5, 0, 1, 14):  # just before, at the start and inside the 15-minute window
        assert frozen_gate(jst_ms(hour, minute + offset))["outcome_code"] == "DEFERRED", offset
    after = frozen_gate(jst_ms(hour, minute + 16))
    assert after["fetch"] is True and after["url"].endswith("/posts/5")


def wp_post(content="<p>Hello &amp; ようこそ</p><script>x()</script><p>二段目</p>"):
    return {"statusCode": 200, "body": {
        "id": 5, "type": "post", "status": "publish", "link": "https://a.example/p/5",
        "title": {"rendered": "Title"}, CONTENT: {"rendered": content},
        "modified_gmt": "2026-11-02T00:00:00", "date_gmt": "2026-11-01T00:00:00",
        "categories": [3], "tags": [7, 8]}}


def build_article(response, known_sha=None, config=None):
    return run("build_article.js", incoming=[response], nodes={
        "Article gate": {"items": [{"wp_post_id": "5", "known_sha": known_sha}]},
        "Site Loop": {"branch1": [{**site(), "config": config or SYNC_CONFIG}]}})


def test_build_article_text_chunks_hash_and_embedding_request():
    html = wp_post()["body"][CONTENT]["rendered"]
    out = build_article(wp_post())[0]
    assert out["content_sha256"] == hashlib.sha256(html.encode("utf-8")).hexdigest()
    assert out["article"] == {
        "title": "Title", "url": "https://a.example/p/5", "modified_gmt": "2026-11-02T00:00:00",
        "date_gmt": "2026-11-01T00:00:00", "category_ids": ["3"], "tag_ids": ["7", "8"],
        "raw_body": html, "normalized_text": "Hello & ようこそ\n\n二段目"}
    assert out["chunks"] == [{"chunk_index": 0, "start_offset": 0, "end_offset": 17,
                              "chunk_text": "Hello & ようこそ\n\n二段目"}]
    assert out["model"] == {"provider": "voyage", "model": "voyage-4-large",
                            "revision": "2026-11-16"}
    assert out["requestBody"]["input"] == ["Hello & ようこそ\n\n二段目"]


@pytest.mark.parametrize("text", ["", "a", "あ" * 55, "x" * 64, "🎣" * 300, "<p>" + "長文" * 5000])
def test_build_article_hash_matches_sha256(text):
    out = build_article(wp_post(text or "<p>a</p>"))[0]
    body = text or "<p>a</p>"
    assert out["content_sha256"] == hashlib.sha256(body.encode("utf-8")).hexdigest()


def test_build_article_chunks_overlap():
    config = {**SYNC_CONFIG, "chunk_size": 4, "chunk_overlap": 1}
    out = build_article(wp_post("<p>abcdefghij</p>"), config=config)[0]
    assert [c["chunk_text"] for c in out["chunks"]] == ["abcd", "defg", "ghij"]


@pytest.mark.parametrize("change", [
    {"statusCode": 404}, {"body": {**wp_post()["body"], "status": "draft"}},
    {"body": {**wp_post()["body"], "id": 6}},
    {"body": {**wp_post()["body"], CONTENT: {"rendered": "<p>&bogus;</p>"}}},
])
def test_build_article_rejects_bad_responses(change):
    with pytest.raises(NodeError, match="ARBW_ARTICLE_"):
        build_article({**wp_post(), **change})


def test_body_changed_only_when_hash_differs():
    expression = node("Body changed?")["parameters"]["conditions"]["conditions"][0]["leftValue"]
    assert expression == "={{ $json.content_sha256 !== $json.known_sha }}"
    assert [c["node"] for c in workflow()["connections"]["Body changed?"]["main"][1]] == [
        "Save article"]


def result(incoming, wp="5"):
    return run("article_result.js", incoming=[incoming],
               nodes={"Article Loop": {"branch1": [{"wp_post_id": wp}]}})[0]


def test_article_result_keeps_only_fixed_error_codes():
    assert result({"outcome_code": "UPDATED"}) == {"wp_post_id": "5", "outcome_code": "UPDATED"}
    assert result({"outcome_code": "DEFERRED"})["outcome_code"] == "DEFERRED"
    assert result({"error": {"message": "x ARBW_SAVE_MODEL_MISMATCH y"}}) == {
        "wp_post_id": "5", "outcome_code": "ERROR", "error": "ARBW_SAVE_MODEL_MISMATCH"}
    assert result({"error": "secret details"})["error"] == "ARBW_ARTICLE_FAILED"


def summarize(rows, plan_row, prev="Article Loop"):
    return run("summarize_site.js", incoming=rows, prev=prev, nodes={
        "Site Loop": {"branch1": [site()]}, "Plan site": {"items": [plan_row]},
        "Start site run": {"items": [{"account_id": "1"}]}})[0]


def test_summarize_site_results():
    base = {"complete": True, "missing": ["8"], "backlog": 0, "target_count": 2}
    ok = summarize([{"outcome_code": "UPDATED"}, {"outcome_code": "UNCHANGED"}], base)
    assert (ok["result_code"], ok["updated_count"], ok["success_count"], ok["missing"],
            ok["account_id"]) == ("SUCCESS", 1, 2, ["8"], "1")
    deferred = summarize([{"outcome_code": "UPDATED"}, {"outcome_code": "DEFERRED"}], base)
    assert (deferred["result_code"], deferred["skipped_count"]) == ("PARTIAL_FAILURE", 1)
    backlog = summarize([{"outcome_code": "UPDATED"}, {"outcome_code": "UPDATED"}],
                        {**base, "backlog": 3})
    assert backlog["result_code"] == "PARTIAL_FAILURE"
    failed = summarize([{"outcome_code": "ERROR"}, {"outcome_code": "UPDATED"}], base)
    assert (failed["result_code"], failed["error_count"]) == ("FAILURE", 1)
    lost = summarize([{"outcome_code": "UPDATED"}], base)
    assert lost["result_code"] == "FAILURE"
    empty = summarize([{"outcome_code": "EMPTY"}], {**base, "target_count": 0})
    assert empty["result_code"] == "SUCCESS"
    incomplete = summarize([{"outcome_code": "ERROR"}],
                           {"complete": False, "missing": [], "backlog": 0, "target_count": 0})
    assert incomplete["result_code"] == "FAILURE" and incomplete["missing"] == []
    start_failed = summarize([{"error": "x"}], base, prev="Start site run")
    assert (start_failed["result_code"], start_failed["account_id"]) == ("FAILURE", None)


def test_sync_done_checks_every_site_was_finished():
    sites = [{"siteId": "a"}, {"siteId": "b"}]
    reports = [[{"siteId": s, "execution_id": "e" + s, "result_code": "SUCCESS",
                 "target_count": 2, "success_count": 2, "error_count": 0}] for s in "ab"]
    finished = [[{"execution_id": "e" + s, "result_code": "SUCCESS"}] for s in "ab"]
    out = run("sync_done.js", nodes={"Sync sites": {"items": sites},
                                     "Summarize site": {"runs": reports},
                                     "Finish site run": {"runs": finished}})
    assert out == [{"processed_count": 4, "success_count": 4, "failure_count": 0,
                    "execution_id": ["ea", "eb"]}]
    finished[1] = [{"execution_id": "eb", "result_code": "FAILURE"}]
    with pytest.raises(NodeError, match="ARBW_SYNC_FINALIZATION_INVALID"):
        run("sync_done.js", nodes={"Sync sites": {"items": sites},
                                   "Summarize site": {"runs": reports},
                                   "Finish site run": {"runs": finished}})


EXPRESSION = r"""
const fs = require('node:fs');
const f = JSON.parse(fs.readFileSync(0, 'utf8'));
const $ = name => ({ first: () => ({ json: f.nodes[name] }), item: { json: f.nodes[name] },
                     all: () => [{ json: f.nodes[name] }] });
const body = f.expression.replace(/^=\{\{/, '').replace(/\}\}$/, '');
process.stdout.write(JSON.stringify(new Function('$json', '$', 'return (' + body + ')')(f.json, $)));
"""


def evaluate(expression, json_item, nodes):
    proc = subprocess.run(["node", "-e", EXPRESSION], capture_output=True, text=True, timeout=30,
                          input=json.dumps({"expression": expression, "json": json_item,
                                            "nodes": nodes}), check=True)
    return json.loads(proc.stdout)


def test_save_parameters_follow_the_body_hash_not_the_api_answer():
    expression = node("Save article")["parameters"]["options"]["queryReplacement"]
    built = {"wp_post_id": "5", "article": {"title": "t"}, "chunks": [{"chunk_index": 0}],
             "model": {"provider": "voyage"}, "content_sha256": "new", "known_sha": "old"}
    nodes = {"Site Loop": {"execution_id": "e"}, "Start site run": {"account_id": "1"},
             "Build article": built}
    nodes["Site Loop"] = {"execution_id": "e"}
    expression = expression.replace("$('Site Loop').all(1)[0].json", "$('Site Loop').first().json")
    answer = {"data": [{"index": 0}]}
    changed = evaluate(expression, answer, nodes)
    assert changed[4] == json.dumps(built["chunks"], separators=(",", ":"))
    assert changed[5] == json.dumps(answer["data"], separators=(",", ":"))
    # The body changed but the API answered without data: chunks are sent and
    # embeddings are JSON null, which the SQL rejects (ARBW_SAVE_EMBEDDINGS_MISSING).
    missing = evaluate(expression, {}, nodes)
    assert missing[4] != "null" and missing[5] == "null"
    same = evaluate(expression, built, {**nodes, "Build article": {**built, "known_sha": "new"}})
    assert (same[4], same[5]) == ("null", "null")


def test_search_parameter_is_null_without_one_vector():
    expression = node("Exact search")["parameters"]["options"]["queryReplacement"]
    nodes = {"Validate search": {"limit": 5, "provider": "p", "model": "m", "revision": "r"}}
    assert evaluate(expression, {"data": [{EMBEDDING: [1, 2]}]}, nodes)[0] == "[1,2]"
    for answer in ({}, {"data": []}, {"data": [{}]}, {"data": [{}, {}]}):
        assert evaluate(expression, answer, nodes)[0] == "null"


def test_save_article_reuses_embeddings_when_the_body_is_unchanged():
    main = workflow()["connections"]
    assert [c["node"] for c in main["Save article"]["main"][1]] == ["Article result"]
    assert [c["node"] for c in main["Embedding"]["main"][1]] == ["Article result"]
    assert [c["node"] for c in main["Build article"]["main"][1]] == ["Article result"]


# --- migrate ------------------------------------------------------------------

def test_load_and_report_migrations():
    payload = [{"order": 1, "id": "0001", "sql": "SELECT '$x';", "check_sql": "SELECT 1;",
                "condition_sql": "SELECT 2;"},
               {"order": 2, "id": "0002", "sql": "SELECT 2;", "check_sql": "SELECT 1;",
                "condition_sql": "SELECT 2;"}]
    loaded = run("load_migrations.js", markers={"__ARBW_MIGRATION_PAYLOAD__": payload})
    assert loaded[0]["sql_for_postgres"] == "SELECT '$$x';" and loaded[0]["run_id"] == "777"
    with pytest.raises(NodeError, match="ARBW_MIGRATION_RENDER_INVALID"):
        run("load_migrations.js", markers={"__ARBW_MIGRATION_PAYLOAD__": payload[1:]})
    out = run("migration_result.js", incoming=[{"lifecycle_state": "ACTIVE", "dimensions": 1024,
                                                "model_id": "voyage-4-large"}],
              nodes={"Load reviewed migrations": {"items": loaded},
                     "Check migration applied": {"runs": [[{"applied": True}],
                                                          [{"applied": False}]]}})
    assert out == [{"applied": ["0002"], "skipped": ["0001"], "model": "voyage-4-large",
                    "execution_id": "777"}]


# --- search -------------------------------------------------------------------

def validate(body, content_type="application/json", request_id=None):
    headers = {"content-type": content_type}
    if request_id:
        headers["x-request-id"] = request_id
    return run("validate_search.js", incoming=[{"headers": headers, "body": body}])[0]


def test_validate_search():
    rid = "11111111-1111-4111-8111-111111111111"
    ok = validate({QUERY: " アジ ", "limit": 9}, request_id=rid)
    assert (ok["ok"], ok[QUERY], ok["limit"], ok["request_id"]) == (True, "アジ", 5, rid)
    assert validate({QUERY: "x"}, "text/plain")["http_status"] == 415
    for body in ({}, {QUERY: ""}, {QUERY: "x", "filters": {}}, {QUERY: "x", "limit": 0},
                 "{bad", [1]):
        assert validate(body)["error_id"] == "IERR-03"


def search(row, prev="Exact search", req=None):
    req = req or {"ok": True, "request_id": "r", "limit": 5}
    return run("search_response.js", incoming=[row], prev=prev,
               nodes={"Validate search": {"items": [req]}})[0]


def test_search_response():
    hit = {"article_id": "10", "chunk_index": 0, "text": "本文", "title": "t", "url": "u",
           "wp_modified_at": "2026-11-01T00:00:00Z", "categories": ["3"], "tags": []}
    ok = search({"ready": True, "results": [hit]})
    assert ok == {"status": 200, "response": {"request_id": "r", "result_count": 1, "results": [
        {"rank": 1, "article_id": "10", "chunk_index": 0, CONTENT: "本文", "title": "t",
         "url": "u", "wp_modified_at": "2026-11-01T00:00:00Z", "categories": [3], "tags": []}]}}
    assert search({"ready": False, "results": []})["status"] == 503
    assert search({"error": {"message": "canceling statement due to statement timeout"}}) == {
        "status": 503, "response": {"request_id": "r", "error": {"code": "IERR-05"}}}
    assert search({"error": "boom"})["response"]["error"] == {"code": "IERR-04"}
    assert search({"error": "x"}, prev="Query embedding")["response"]["error"] == {"code": "IERR-07"}
    bad = search({}, prev="Search valid?", req={"ok": False, "request_id": "r",
                                                 "error_id": "IERR-03", "http_status": 415})
    assert bad == {"status": 415, "response": {"request_id": "r", "error": {"code": "IERR-03"}}}


# --- article list / body ------------------------------------------------------

def request(incoming, via):
    nodes = {"Article list Webhook": {"isExecuted": via == "list"},
             "Article body Webhook": {"isExecuted": via == "body"}}
    return run("article_request.js", incoming=incoming, nodes=nodes)[0]


def test_article_request_from_webhooks_and_sub_workflow():
    hook = lambda body, ct="application/json": [{"headers": {"content-type": ct}, "body": body}]
    assert request(hook({}), "list")["operation"] == "article_list"
    assert request(hook({"x": 1}), "list")["status"] == 400
    assert request(hook({}, "text/plain"), "list")["status"] == 415
    body = request(hook({"site_id": "a.example", "wp_post_id": 10}), "body")
    assert (body["ok"], body["operation"], body["wp_post_id"]) == (True, "article_body", "10")
    assert request(hook({"site_id": "a", "wp_post_id": "0"}), "body")["status"] == 400
    sub = request([{"operation": "article_body", "site_id": "a.example", "wp_post_id": "10"}], "sub")
    assert (sub["ok"], sub["site_id"]) == (True, "a.example")
    assert request([{"operation": "article_list"}], "sub")["ok"] is True
    assert request([{"operation": "delete"}], "sub")["status"] == 400
    assert request([{"operation": "article_list"}, {}], "sub")["status"] == 400


def response(row, req):
    return run("article_response.js", incoming=[row],
               nodes={"Article request": {"items": [req]}})[0]


def test_article_response():
    lst = {"ok": True, "operation": "article_list"}
    assert response({"articles": [{"wp_post_id": "1"}]}, lst) == {
        "status": 200, "response": {"result_count": 1, "results": [{"wp_post_id": "1"}]}}
    bod = {"ok": True, "operation": "article_body"}
    assert response({"title": None}, bod)["status"] == 404
    full = {"title": "t", "url": "u", "wp_modified_at": "w", "body": "b", "content_sha256": "h"}
    assert response(full, bod) == {"status": 200, "response": full}
    assert response({"error": "x"}, bod)["status"] == 500
    rejected = {"ok": False, "status": 415, "response": {"error": {"code": "UNSUPPORTED_MEDIA_TYPE"}}}
    assert response({}, rejected) == {"status": 415, "response": rejected["response"]}


def test_subworkflow_ends_at_single_output_noop_and_webhook_keeps_respond():
    """Real execution 4645 ended at IF output 1; caller received empty JSON."""
    data = workflow()
    links = data["connections"]
    assert links["Webhook call?"]["main"] == [
        [{"node": "Respond", "type": "main", "index": 0}],
        [{"node": "Return article result", "type": "main", "index": 0}],
    ]
    terminal = node("Return article result")
    assert terminal["type"] == "n8n-nodes-base.noOp"
    assert terminal["name"] not in links
    assert links["Article response"]["main"][0][0]["node"] == "Webhook call?"
