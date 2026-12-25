#!/usr/bin/env python3
"""Build manufacturing/n8n/arbw/wf_arbw.json: the single ARBW workflow (Issue #154).

The Code-node JavaScript lives next to this file (*.js) and the SQL in
manufacturing/sql/*.sql, so both can be read, reviewed and tested as files.
Run this script after editing them; a test checks the JSON is up to date.

Deploy-time values stay as __ARBW_*__ markers, as in the six current workflows.
Postgres credentials are chosen per node at deploy time (POSTGRES_ROLE below).
"""
from __future__ import annotations

import json
from pathlib import Path

JS = Path(__file__).resolve().parent
SQL = JS.parents[1] / "sql"
OUTPUT = JS / "wf_arbw.json"
NAME = "ARBW"

RUN_WEBHOOK = {"id": "__ENV:ARBW_RUN_WEBHOOK_CREDENTIAL_ID__", "name": "ARBW / Run Webhook"}
SEARCH_CALLER = {"id": "__ARBW_SEARCH_CALLER_CREDENTIAL_ID__", "name": "ARBW / Search Caller"}

# Which Postgres credential each Postgres node uses (assigned at deploy time).
POSTGRES_ROLE = {
    "Start site run": "ARBW / Postgres",
    "Save article": "ARBW / Postgres",
    "Finish site run": "ARBW / Postgres",
    "Insert keyword": "ARBW / Postgres",
    "Check migration applied": "ARBW / Postgres Migrator",
    "Apply migration": "ARBW / Postgres Migrator",
    "Register embedding condition": "ARBW / Postgres Migrator",
    "Exact search": "ARBW / Postgres Search",
    "Read articles": "ARBW / Postgres Search",
}

# Postgres queries that are expressions (migration SQL comes from the reviewed renderers).
MIGRATION_QUERIES = {
    "Check migration applied": "={{ $json['check_sql_for_postgres'] }}",
    "Apply migration": "={{ $json.applied ? 'SELECT true AS applied;' : $('Migration loop').item.json.sql_for_postgres }}",
    "Register embedding condition": "={{ $('Load reviewed migrations').first(0).json.condition_sql_for_postgres }}",
}

# Postgres queries checked in as SQL files.
SQL_FILES = {
    "Start site run": "arbw_start_site_run.sql",
    "Save article": "arbw_save_article.sql",
    "Finish site run": "arbw_finish_site_run.sql",
    "Exact search": "arbw_search.sql",
    "Read articles": "arbw_article_read.sql",
    "Insert keyword": "n8n_insert_article_keyword.sql",
}

nodes: list[dict] = []
connections: dict = {}


def add(name, kind, version, position, parameters, **extra):
    node = {"parameters": parameters, "name": name, "type": "n8n-nodes-base." + kind,
            "typeVersion": version, "position": list(position)}
    node.update(extra)
    nodes.append(node)
    return name


def code(name, file, position, **extra):
    source = (JS / file).read_text(encoding="utf-8").rstrip("\n")
    return add(name, "code", 2, position, {"jsCode": source}, **extra)


def postgres(name, position, replacement=None, **extra):
    query = MIGRATION_QUERIES.get(name) or (SQL / SQL_FILES[name]).read_text(encoding="utf-8")
    options = {"queryReplacement": replacement} if replacement else {}
    return add(name, "postgres", 2.5, position,
               {"resource": "database", "operation": "executeQuery", "query": query,
                "options": options}, **extra)


def webhook(name, path, position, credential, response_mode):
    parameters = {"httpMethod": "POST", "path": path, "authentication": "headerAuth",
                  "responseMode": response_mode, "options": {}}
    if response_mode == "lastNode":
        parameters["responseData"] = "allEntries"
    return add(name, "webhook", 2, position, parameters, webhookId="arbw-" + path.replace("/", "-"),
               credentials={"httpHeaderAuth": dict(credential)})


def flag_if(name, position, expression):
    return add(name, "if", 2.2, position, {
        "conditions": {
            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict",
                        "version": 2},
            "combinator": "and",
            "conditions": [{"id": name, "leftValue": expression, "rightValue": True,
                            "operator": {"type": "boolean", "operation": "true",
                                         "singleValue": True}}]},
        "options": {}})


def loop(name, position, reset=False):
    return add(name, "splitInBatches", 3, position,
               {"batchSize": 1, "options": {"reset": reset}})


def link(source, *targets_per_output):
    connections[source] = {"main": [
        [{"node": t, "type": "main", "index": 0} for t in targets]
        for targets in targets_per_output]}


def build_sync():
    add("Daily 01:00 JST", "scheduleTrigger", 1.2, (0, 0),
        {"rule": {"interval": [{"field": "cronExpression", "expression": "0 1 * * *"}]}})
    webhook("ARBW Run Webhook", "arbw-sync", (0, 200), RUN_WEBHOOK, "lastNode")
    code("Sync sites", "sync_sites.js", (220, 100))
    loop("Site Loop", (440, 100))
    postgres("Start site run", (660, 200),
             "={{ [$json.execution_id, $json.trigger_type, $json.siteId] }}",
             onError="continueErrorOutput")
    add("WP list", "httpRequest", 4.2, (880, 200), {
        "method": "GET",
        "url": "={{ $('Site Loop').all(1)[0].json.baseUrl + '/wp-json/wp/v2/posts' }}",
        "authentication": "none", "sendQuery": True,
        "queryParameters": {"parameters": [
            {"name": "status", "value": "publish"}, {"name": "per_page", "value": "100"},
            {"name": "_fields", "value": "id,modified_gmt"}]},
        "options": {
            "response": {"response": {"fullResponse": True, "neverError": True,
                                      "responseFormat": "json"}},
            "pagination": {"pagination": {
                "paginationMode": "updateAParameterInEachRequest",
                "parameters": {"parameters": [
                    {"type": "qs", "name": "page", "value": "={{ $pageCount + 1 }}"}]},
                "paginationCompleteWhen": "other",
                "completeExpression": "={{ $response.statusCode !== 200 || !/^(?:0|[1-9][0-9]*)$/.test(String($response.headers['x-wp-totalpages'] ?? '')) || ($pageCount >= Math.max(1,Number($response.headers['x-wp-totalpages']))) }}",
                "limitPagesFetched": True, "maxRequests": 1000}},
            "timeout": "__ARBW_IF01_TIMEOUT_MS__"}},
        onError="continueRegularOutput", alwaysOutputData=True)
    code("Plan site", "plan_site.js", (1100, 200))
    loop("Article Loop", (1320, 200), reset="={{ $prevNode.name === 'Plan site' }}")
    code("Article gate", "article_gate.js", (1540, 300))
    flag_if("Fetch article?", (1760, 300), "={{ $json.fetch }}")
    add("WP article", "httpRequest", 4.2, (1980, 200), {
        "method": "GET", "url": "={{ $json.url }}", "authentication": "none",
        "options": {"response": {"response": {"fullResponse": True, "neverError": True,
                                              "responseFormat": "json"}},
                    "timeout": "__ARBW_IF02_TIMEOUT_MS__"}},
        onError="continueRegularOutput")
    code("Build article", "build_article.js", (2200, 200), onError="continueErrorOutput")
    flag_if("Body changed?", (2420, 200), "={{ $json.content_sha256 !== $json.known_sha }}")
    add("Embedding", "httpRequest", 4.2, (2640, 100), {
        "method": "POST", "url": "__ARBW_EMBEDDING_ENDPOINT__",
        "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
        "sendBody": True, "contentType": "json", "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify($json.requestBody) }}",
        "options": {"timeout": "__ARBW_IF03_TIMEOUT_MS__",
                    "response": {"response": {"responseFormat": "json"}}}},
        onError="continueErrorOutput", retryOnFail=True,
        maxTries="__ARBW_IF03_MAX_TRIES__", waitBetweenTries="__ARBW_IF03_RETRY_DELAY_MS__")
    postgres("Save article", (2860, 200),
             "={{ [$('Site Loop').all(1)[0].json.execution_id, "
             "$('Start site run').first(0).json.account_id, "
             "$('Build article').item.json.wp_post_id, "
             "JSON.stringify($('Build article').item.json.article), "
             "$('Build article').item.json.content_sha256 === $('Build article').item.json.known_sha "
             "? 'null' : JSON.stringify($('Build article').item.json.chunks), "
             "$('Build article').item.json.content_sha256 === $('Build article').item.json.known_sha "
             "? 'null' : JSON.stringify($json.data ?? null), "
             "JSON.stringify($('Build article').item.json.model)] }}",
             onError="continueErrorOutput")
    code("Article result", "article_result.js", (3080, 400))
    code("Summarize site", "summarize_site.js", (1540, 0))
    postgres("Finish site run", (1760, 0),
             "={{ [$json.execution_id, $json.account_id, JSON.stringify($json.missing), "
             "$json.result_code, $json.target_count, $json.updated_count, $json.error_count, "
             "$json.skipped_count] }}")
    code("Sync done", "sync_done.js", (660, 0))

    link("Daily 01:00 JST", ["Sync sites"])
    link("ARBW Run Webhook", ["Sync sites"])
    link("Sync sites", ["Site Loop"])
    link("Site Loop", ["Sync done"], ["Start site run"])
    link("Start site run", ["WP list"], ["Summarize site"])
    link("WP list", ["Plan site"])
    link("Plan site", ["Article Loop"])
    link("Article Loop", ["Summarize site"], ["Article gate"])
    link("Article gate", ["Fetch article?"])
    link("Fetch article?", ["WP article"], ["Article result"])
    link("WP article", ["Build article"])
    link("Build article", ["Body changed?"], ["Article result"])
    link("Body changed?", ["Embedding"], ["Save article"])
    link("Embedding", ["Save article"], ["Article result"])
    link("Save article", ["Article result"], ["Article result"])
    link("Article result", ["Article Loop"])
    link("Summarize site", ["Finish site run"])
    link("Finish site run", ["Site Loop"])


def build_migrate():
    webhook("Migrate Webhook", "arbw-migrate", (0, 700), RUN_WEBHOOK, "lastNode")
    code("Load reviewed migrations", "load_migrations.js", (220, 700))
    loop("Migration loop", (440, 700))
    postgres("Check migration applied", (660, 800))
    postgres("Apply migration", (880, 800), alwaysOutputData=True)
    postgres("Register embedding condition", (660, 600))
    code("Migration result", "migration_result.js", (880, 600))
    link("Migrate Webhook", ["Load reviewed migrations"])
    link("Load reviewed migrations", ["Migration loop"])
    link("Migration loop", ["Register embedding condition"], ["Check migration applied"])
    link("Check migration applied", ["Apply migration"])
    link("Apply migration", ["Migration loop"])
    link("Register embedding condition", ["Migration result"])


def build_search():
    webhook("Search Webhook", "v1/knowledge/search", (0, 1100), SEARCH_CALLER, "responseNode")
    code("Validate search", "validate_search.js", (220, 1100))
    flag_if("Search valid?", (440, 1100), "={{ $json.ok }}")
    add("Query embedding", "httpRequest", 4.2, (660, 1000), {
        "method": "POST", "url": "__ARBW_SEARCH_ENDPOINT__",
        "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
        "sendHeaders": True,
        "headerParameters": {"parameters": [{"name": "Content-Type", "value": "application/json"}]},
        "sendBody": True, "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify({model:$json.model,input:[$json.query],input_type:'query',output_dimension:1024}) }}",
        "options": {"timeout": "__ARBW_SEARCH_TIMEOUT_MS__"}},
        onError="continueErrorOutput", retryOnFail=False,
        credentials={"httpHeaderAuth": {"id": "__ARBW_VOYAGE_CREDENTIAL_ID__",
                                        "name": "ARBW / Voyage"}})
    postgres("Exact search", (880, 1000),
             "={{ [Array.isArray($json.data) && $json.data.length === 1 "
             "? JSON.stringify($json.data[0].embedding ?? null) : 'null', "
             "$('Validate search').first(0).json.limit, $('Validate search').first(0).json.provider, "
             "$('Validate search').first(0).json.model, $('Validate search').first(0).json.revision] }}",
             onError="continueErrorOutput", alwaysOutputData=True)
    code("Search response", "search_response.js", (1100, 1100))
    add("Respond", "respondToWebhook", 1.4, (1320, 1200),
        {"respondWith": "json", "responseBody": "={{ $json.response }}",
         "options": {"responseCode": "={{ $json.status }}"}})
    link("Search Webhook", ["Validate search"])
    link("Validate search", ["Search valid?"])
    link("Search valid?", ["Query embedding"], ["Search response"])
    link("Query embedding", ["Exact search"], ["Search response"])
    link("Exact search", ["Search response"], ["Search response"])
    link("Search response", ["Respond"])


def build_articles():
    webhook("Article list Webhook", "v1/knowledge/articles", (0, 1400), SEARCH_CALLER, "responseNode")
    webhook("Article body Webhook", "v1/knowledge/articles/body", (0, 1600), SEARCH_CALLER,
            "responseNode")
    add("Article sub-workflow", "executeWorkflowTrigger", 1.1, (0, 1800),
        {"inputSource": "passthrough"})
    code("Article request", "article_request.js", (220, 1600))
    postgres("Read articles", (440, 1600),
             "={{ [$json.operation, $json.site_id, $json.wp_post_id] }}",
             onError="continueErrorOutput", alwaysOutputData=True)
    code("Article response", "article_response.js", (660, 1600))
    flag_if("Webhook call?", (880, 1600),
            "={{ $('Article list Webhook').isExecuted || $('Article body Webhook').isExecuted }}")
    for source in ("Article list Webhook", "Article body Webhook", "Article sub-workflow"):
        link(source, ["Article request"])
    link("Article request", ["Read articles"])
    link("Read articles", ["Article response"], ["Article response"])
    link("Article response", ["Webhook call?"])
    # Execute Workflow returns the last node's first output. End the sub-workflow
    # branch at an explicit single-output node instead of an unconnected IF output.
    add("Return article result", "noOp", 1, (1100, 1800), {})
    link("Webhook call?", ["Respond"], ["Return article result"])


def build_keyword():
    webhook("Keyword Webhook", "arbw-keyword-worker", (0, 2100), RUN_WEBHOOK, "lastNode")
    code("Validate operation", "validate_operation.js", (220, 2100))
    rules = [{"conditions": {
        "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
        "combinator": "and",
        "conditions": [{"leftValue": "={{ $json.op }}", "rightValue": op,
                        "operator": {"type": "string", "operation": "equals"}}]},
        "renameOutput": True, "outputKey": op} for op in ("queue", "count", "generate", "insert")]
    add("Keyword route", "switch", 3.2, (440, 2100), {"rules": {"values": rules}, "options": {}})
    add("Read SHAMAN queue", "googleSheets", 4.5, (660, 2000), {
        "authentication": "serviceAccount", "resource": "sheet", "operation": "read",
        "documentId": {"__rl": True, "value": "REPLACE_WITH_SPREADSHEET_ID",
                       "mode": "id"},
        "sheetName": {"__rl": True, "value": "記事キュー", "mode": "name"},
        "options": {"dataLocationOnSheet": {"values": {
            "rangeDefinition": "specifyRange", "headerRow": 3, "firstDataRow": 4}}}},
        credentials={"googleApi": {"name": "Google / Sheets",
                                   "id": "__ARBW_GOOGLE_SHEETS_CREDENTIAL_ID__"}},
        alwaysOutputData=True)
    code("Normalize queue", "normalize_queue.js", (880, 2000))
    gemini = {"name": "Gemini API", "id": "__ARBW_GEMINI_CREDENTIAL_ID__"}
    base = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:"
    add("Gemini countTokens", "httpRequest", 4.2, (660, 2150), {
        "method": "POST", "url": base + "countTokens",
        "authentication": "predefinedCredentialType", "nodeCredentialType": "googlePalmApi",
        "sendBody": True, "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify({contents:[{role:'user',parts:[{text:$json.prompt}]}]}) }}",
        "options": {"timeout": 60000}},
        credentials={"googlePalmApi": dict(gemini)}, retryOnFail=False)
    add("Gemini generateContent", "httpRequest", 4.2, (660, 2300), {
        "method": "POST", "url": base + "generateContent",
        "authentication": "predefinedCredentialType", "nodeCredentialType": "googlePalmApi",
        "sendBody": True, "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify({contents:[{role:'user',parts:[{text:$json.prompt}]}],generationConfig:{responseMimeType:'application/json',maxOutputTokens:2048,temperature:0} }) }}",
        "options": {"timeout": 60000}},
        credentials={"googlePalmApi": dict(gemini)}, retryOnFail=False)
    postgres("Insert keyword", (660, 2450), "={{ [JSON.stringify($json.payload)] }}")
    link("Keyword Webhook", ["Validate operation"])
    link("Validate operation", ["Keyword route"])
    link("Keyword route", ["Read SHAMAN queue"], ["Gemini countTokens"],
         ["Gemini generateContent"], ["Insert keyword"])
    link("Read SHAMAN queue", ["Normalize queue"])


def build() -> dict:
    nodes.clear()
    connections.clear()
    build_sync()
    build_migrate()
    build_search()
    build_articles()
    build_keyword()
    return {
        "name": NAME,
        "nodes": nodes,
        "connections": connections,
        "settings": {"executionOrder": "v1", "timezone": "Asia/Tokyo",
                     "saveDataSuccessExecution": "all", "saveDataErrorExecution": "all",
                     "saveManualExecutions": True},
    }


def render() -> str:
    return json.dumps(build(), ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    OUTPUT.write_text(render(), encoding="utf-8")
    print(f"{OUTPUT.name}: {len(nodes)} nodes")
