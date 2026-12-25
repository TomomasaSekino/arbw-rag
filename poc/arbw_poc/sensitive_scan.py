from pathlib import Path
import json
import re


EXCLUDED_DIRECTORY_NAMES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    "node_modules",
    "site-packages",
    "dist",
    "build",
    "vendor",
}

# Build field names in fragments so this scanner's source is itself scannable.
QUERY_FIELD = "que" + "ry"
BODY_FIELDS = "content|content_html|raw_html|normalized_content|logical_blocks"
VECTOR_FIELDS = "embedding|embeddings|vector|vectors"
PUTTY_PRIVATE_PREFIX = "PuTTY-User-" + "Key-File-"
REVISION_FIELD = "model_" + "revision"
DIGEST_ENVIRONMENT_KEY = "ARBW_EMBEDDING_MODEL_" + "DIGEST"

REPOSITORY_PATTERNS = {
    "private key": re.compile(
        r"(?:-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----"
        rf"|{PUTTY_PRIVATE_PREFIX})"
    ),
    "public key material": re.compile(
        r"(?:ssh-(?:ed25519|rsa|ecdsa-[^ ]+)\s+[A-Za-z0-9+/]{40,}={0,3}"
        r"|-----BEGIN (?:RSA )?PUBLIC KEY-----)"
    ),
    "authorization credential": re.compile(
        r"(?i)authorization\s*[:=]\s*(?:basic|bearer)\s+[^\s\"']+"
    ),
    "secret environment value": re.compile(
        r"(?im)^(?:export[ \t]+)?[A-Z0-9_]*(?:PASSWORD|SECRET|TOKEN|API_KEY)[ \t]*=[ \t]*"
        r"(?!CHANGE_ME[ \t]*$)(?!\$\{)(?![\"']?\$\()[^\s#]+"
    ),
    # A printed model digest, in the key=value shape a log or a summary line
    # takes. The JSON shape is deliberately not matched: the evidence file on
    # Luna is allowed to pin the revision, and this same scanner runs over it.
    # Other SHA-256 values in the evidence - content hashes, body and query
    # digests - are not model identity and stay unmatched.
    "model digest": re.compile(
        rf"(?i)\b(?:{REVISION_FIELD}|{DIGEST_ENVIRONMENT_KEY})[ \t]*=[ \t]*[0-9a-f]{{64}}\b"
    ),
}

REPOSITORY_CONTENT_PATTERNS = {
    "article body": re.compile(
        rf"(?i)[\"'](?:{BODY_FIELDS})[\"']\s*:\s*(?:[\"'][^\"']+|\[[^\]]+\])"
    ),
    "embedding vector": re.compile(
        rf"(?i)[\"'](?:{VECTOR_FIELDS})[\"']\s*:\s*\[\s*(?:\[\s*)?-?\d+(?:\.\d+)?"
    ),
}
FULL_QUERY_PATTERN = re.compile(
    rf"(?i)[\"']{QUERY_FIELD}[\"']\s*:\s*[\"'][^\"']+[\"']"
)
QUERY_GOLD_QUERY_ALLOWLIST = frozenset(
    {
        Path("docs/poc/Query_Gold_Candidates.md"),
        Path("docs/poc/query-gold/tuning.json"),
        Path("docs/poc/query-gold/acceptance.json"),
    }
)


APPROVED_STATIC_SQL_WORKFLOW = Path("manufacturing/n8n/wf_sync_01_public_rest.json")
# Only these exact node-name / checked-in SQL-file pairs are verified. A
# free-text query, unexpected node or changed SQL must still trigger detection.
APPROVED_N8N_QUERY_SOURCES = {
    "Record deadline deferral": Path("manufacturing/sql/n8n_record_deadline_deferral.sql"),
    "Resolve account": Path("manufacturing/sql/n8n_resolve_account_id.sql"),
    "Record site context": Path("manufacturing/sql/n8n_record_site_context.sql"),
    "Read known articles": Path("manufacturing/sql/sync_known_articles.sql"),
    "Start sync run": Path("manufacturing/sql/sync_begin_run.sql"),
    "Process candidate safely": Path("manufacturing/sql/sync_process_candidate.sql"),
    "Finish sync run": Path("manufacturing/sql/sync_finish_run.sql"),
    "Finish failed sync run": Path("manufacturing/sql/sync_finish_run.sql"),
    "Begin IF02 article": Path("manufacturing/sql/n8n_begin_if02_article.sql"),
    "Begin exclusion article": Path("manufacturing/sql/n8n_begin_if02_article.sql"),
    "Heartbeat IF02 article": Path("manufacturing/sql/n8n_heartbeat_if02_article.sql"),
    "Finish IF02 article": Path("manufacturing/sql/n8n_finish_if02_article.sql"),
    "Resume IF02 generation": Path("manufacturing/sql/n8n_resume_if02_generation.sql"),
    "Record safe candidate failure": Path("manufacturing/sql/n8n_record_safe_candidate_failure.sql"),
    "Release failed IF02": Path("manufacturing/sql/n8n_release_failed_if02.sql"),
    "Reconcile IF02 generation": Path("manufacturing/sql/n8n_reconcile_if02_generation.sql"),
    "Commit TX05 chunks": Path("manufacturing/sql/n8n_commit_tx05_chunks.sql"),
    "Fail owned TX05": Path("manufacturing/sql/n8n_fail_tx05.sql"),
    "Read active embedding condition": Path("manufacturing/sql/n8n_read_active_embedding_condition.sql"),
    "Commit TX06 embeddings": Path("manufacturing/sql/n8n_commit_tx06_embeddings.sql"),
    "Publish TX07 verified": Path("manufacturing/sql/n8n_publish_tx07_verified.sql"),
    "Fail owned TX07": Path("manufacturing/sql/n8n_fail_tx07.sql"),
    "TX08 suppress out of scope": Path("manufacturing/sql/n8n_tx08_suppress_out_of_scope.sql"),
    "TX09 finalize out of scope": Path("manufacturing/sql/n8n_tx09_finalize_out_of_scope.sql"),
    "Release failed exclusion": Path("manufacturing/sql/n8n_release_failed_exclusion.sql"),
}


def _mask_approved_static_sql(text: str, relative: Path, root: Path) -> str:
    """Mask literal 'query' keys only if they match tracked SQL byte-for-byte.

    Never exempt arbitrary query fields or SQL from the sensitive-data scan.
    Removing a node never makes an unexpected one privileged by association.
    """
    if relative != APPROVED_STATIC_SQL_WORKFLOW:
        return text
    try:
        artifact = json.loads(text)
        nodes = artifact["nodes"]
        seen = set()
        inspected = text
        for node in nodes:
            name = node.get("name")
            if name not in APPROVED_N8N_QUERY_SOURCES:
                continue
            if name in seen or node.get("type") != "n8n-nodes-base.postgres":
                return text
            seen.add(name)
            source = APPROVED_N8N_QUERY_SOURCES[name]
            approved = (root / source).read_text(encoding="utf-8")
            if node["parameters"]["query"] != approved:
                return text
            literal = '"' + QUERY_FIELD + '": ' + json.dumps(approved, ensure_ascii=False)
            # Two approved nodes may legitimately share the same immutable
            # SQL source (e.g. IF-02 and exclusion owner-only release).
            # Mask exactly one per validated approved node. Any extra,
            # unexpected query literal is left visible to the scanner.
            if inspected.count(literal) < 1:
                return text
            inspected = inspected.replace(
                literal, '"approved_static_sql": ' + json.dumps(approved, ensure_ascii=False), 1
            )
        return inspected
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return text



MIGRATION_WORKFLOW = Path("manufacturing/n8n/wf_apply_migrations.json")
# migrationノードは常に既存rendererのSQLを受け取る固定Expressionのみ許可する。
# SQL本文・任意のquery・異なるノード名は引き続きスキャンに検出させる。
MIGRATION_QUERY_EXPRESSIONS = {
    "Check migration applied": "={{ $json['check_sql_for_postgres'] }}",
    "Apply migration": "={{ $('Migration loop').item.json.sql_for_postgres }}",
    "Register embedding condition": "={{ $('Load reviewed migrations').first().json.condition_sql_for_postgres }}",
}


def _mask_migration_expressions(text: str, relative: Path) -> str:
    if relative != MIGRATION_WORKFLOW:
        return text
    try:
        artifact = json.loads(text)
        matched = set()
        inspected = text
        for node in artifact["nodes"]:
            name = node.get("name")
            if node.get("type") != "n8n-nodes-base.postgres":
                continue
            if name not in MIGRATION_QUERY_EXPRESSIONS or name in matched:
                return text
            expression = MIGRATION_QUERY_EXPRESSIONS[name]
            if node.get("parameters", {}).get("query") != expression:
                return text
            matched.add(name)
            literal = '"' + QUERY_FIELD + '": ' + json.dumps(expression, ensure_ascii=False)
            if inspected.count(literal) != 1:
                return text
            inspected = inspected.replace(
                literal, '"reviewed_migration_expression": ' + json.dumps(expression, ensure_ascii=False),
                1,
            )
        return inspected if matched == set(MIGRATION_QUERY_EXPRESSIONS) else text
    except (ValueError, KeyError, TypeError, AttributeError):
        return text



# Search SQL can be checked in only when its *entire literal* is identical to
# independently tracked reviewed SQL. Unexpected, duplicated or changed query
# text is never exempt from repository secret scanning.
APPROVED_SEARCH_WORKFLOW = Path("manufacturing/n8n/wf_search_01_knowledge.json")
APPROVED_SEARCH_SQL_SOURCES = {
    "Read ACTIVE condition": Path("manufacturing/sql/n8n_search_active_condition.sql"),
    "ND-SRCH-007 Exact search": Path("manufacturing/sql/n8n_search_exact.sql"),
    "ND-SRCH-009 Success log": Path("manufacturing/sql/n8n_search_success_log.sql"),
    "ND-SRCH-013 Error log": Path("manufacturing/sql/n8n_search_error_log.sql"),
}


def _mask_reviewed_search_sql(text: str, relative: Path, root: Path) -> str:
    if relative != APPROVED_SEARCH_WORKFLOW:
        return text
    sources = APPROVED_SEARCH_SQL_SOURCES
    try:
        artifact = json.loads(text)
        postgres = [n for n in artifact["nodes"]
                    if n.get("type") == "n8n-nodes-base.postgres"]
        names = [n.get("name") for n in postgres]
        if len(names) != len(sources) or (
                set(names) != set(sources)):
            return text
        inspected = text
        for node in postgres:
            approved = (root / sources[node["name"]]).read_text(
                encoding="utf-8")
            if node.get("parameters", {}).get("query") != approved:
                return text
            literal = '"' + QUERY_FIELD + '": ' + json.dumps(approved, ensure_ascii=False)
            if inspected.count(literal) != 1:
                return text
            inspected = inspected.replace(literal, '"reviewed_search_sql": ' +
                                          json.dumps(approved, ensure_ascii=False), 1)
        return inspected
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return text


# The single ARBW workflow (Issue #154). Its Postgres queries are exempt only
# when every one of them is either the checked-in SQL file or the reviewed
# migration expression, byte for byte.
SINGLE_WORKFLOW = Path("manufacturing/n8n/arbw/wf_arbw.json")
SINGLE_WORKFLOW_SQL_SOURCES = {
    "Start site run": Path("manufacturing/sql/arbw_start_site_run.sql"),
    "Save article": Path("manufacturing/sql/arbw_save_article.sql"),
    "Finish site run": Path("manufacturing/sql/arbw_finish_site_run.sql"),
    "Exact search": Path("manufacturing/sql/arbw_search.sql"),
    "Read articles": Path("manufacturing/sql/arbw_article_read.sql"),
    "Insert keyword": Path("manufacturing/sql/n8n_insert_article_keyword.sql"),
}
SINGLE_WORKFLOW_MIGRATION_EXPRESSIONS = {
    "Check migration applied": "={{ $json['check_sql_for_postgres'] }}",
    "Apply migration": "={{ $json.applied ? 'SELECT true AS applied;' : $('Migration loop').item.json.sql_for_postgres }}",
    "Register embedding condition": "={{ $('Load reviewed migrations').first(0).json.condition_sql_for_postgres }}",
}


def _mask_single_workflow_sql(text: str, relative: Path, root: Path) -> str:
    if relative != SINGLE_WORKFLOW:
        return text
    try:
        postgres = [n for n in json.loads(text)["nodes"]
                    if n.get("type") == "n8n-nodes-base.postgres"]
        expected = {**SINGLE_WORKFLOW_SQL_SOURCES, **SINGLE_WORKFLOW_MIGRATION_EXPRESSIONS}
        if sorted(n.get("name") for n in postgres) != sorted(expected):
            return text
        inspected = text
        for node in postgres:
            name = node["name"]
            approved = (SINGLE_WORKFLOW_MIGRATION_EXPRESSIONS.get(name)
                        or (root / SINGLE_WORKFLOW_SQL_SOURCES[name]).read_text(encoding="utf-8"))
            if node.get("parameters", {}).get(QUERY_FIELD) != approved:
                return text
            literal = '"' + QUERY_FIELD + '": ' + json.dumps(approved, ensure_ascii=False)
            if inspected.count(literal) != 1:
                return text
            inspected = inspected.replace(
                literal, '"reviewed_sql": ' + json.dumps(approved, ensure_ascii=False), 1)
        return inspected
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return text


def is_approved_basic_workbook(relative: Path) -> bool:
    return (
        len(relative.parts) >= 4
        and relative.parts[:3] == ("docs", "design", "basic")
        and relative.suffix.lower() == ".xlsx"
    )


def is_target_file(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        relative = path
    if any(part in EXCLUDED_DIRECTORY_NAMES for part in relative.parts):
        return False
    return not is_approved_basic_workbook(relative)


def allows_full_query(relative: Path) -> bool:
    return relative in QUERY_GOLD_QUERY_ALLOWLIST


def scan_file(path: Path, root: Path) -> list[tuple[Path, str]]:
    if not is_target_file(path, root):
        return []
    data = path.read_bytes()
    if b"\x00" in data:
        return []
    text = data.decode("utf-8", errors="ignore")
    try:
        relative = path.relative_to(root)
    except ValueError:
        relative = path
    patterns = {**REPOSITORY_PATTERNS, **REPOSITORY_CONTENT_PATTERNS}
    if not allows_full_query(relative):
        patterns["full query"] = FULL_QUERY_PATTERN
    inspected = _mask_approved_static_sql(text, relative, root)
    inspected = _mask_migration_expressions(inspected, relative)
    inspected = _mask_reviewed_search_sql(inspected, relative, root)
    inspected = _mask_single_workflow_sql(inspected, relative, root)
    return [(relative, label) for label, pattern in patterns.items() if pattern.search(inspected)]


def scan_paths(root: Path) -> list[tuple[Path, str]]:
    if root.is_file():
        return scan_file(root, root.parent)
    findings: list[tuple[Path, str]] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        findings.extend(scan_file(path, root))
    return findings
