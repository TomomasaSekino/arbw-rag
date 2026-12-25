from pathlib import Path
import json

from arbw_poc.sensitive_scan import (
    QUERY_FIELD,
    QUERY_GOLD_QUERY_ALLOWLIST,
    is_target_file,
    scan_paths,
    _mask_approved_static_sql,
)


RAW_HTML_FIELD = "raw_" + "html"
NORMALIZED_CONTENT_FIELD = "normalized_" + "content"
VECTOR_FIELD = "vec" + "tor"
EMBEDDING_FIELD = "embed" + "ding"


def test_query_gold_allowlist_is_exact() -> None:
    assert QUERY_GOLD_QUERY_ALLOWLIST == frozenset(
        {
            Path("docs/poc/Query_Gold_Candidates.md"),
            Path("docs/poc/query-gold/tuning.json"),
            Path("docs/poc/query-gold/acceptance.json"),
        }
    )


def test_scanner_covers_extensionless_keys_and_all_required_suffixes(tmp_path: Path) -> None:
    samples = {
        "id_secret": "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
        "client.pem": "-----BEGIN " + "RSA PRIVATE KEY-----",
        "client.key": "-----BEGIN " + "EC PRIVATE KEY-----",
        "client.pub": "ssh-ed25519 " + "A" * 48,
        "code.py": "Authorization: " + "Bearer exposed-token",
        "run.sh": "safe=true",
        "config.yaml": "safe: true",
        "config.yml": "safe: true",
        "project.toml": "safe = true",
        ".env.local": "ARBW_WORDPRESS_APP_" + "PASSWORD=exposed-password",
        "result.json": "safe metadata",
        "rows.csv": "safe,value\n",
        "notes.md": "safe",
        "service.log": "safe",
        "README": "safe",
    }
    for name, content in samples.items():
        (tmp_path / name).write_text(content, encoding="utf-8")

    findings = scan_paths(tmp_path)
    labels = {label for _path, label in findings}
    paths = {path.as_posix() for path, _label in findings}
    assert {"private key", "public key material", "authorization credential"} <= labels
    assert "secret environment value" in labels
    assert {"id_secret", "client.pem", "client.key", "client.pub", ".env.local"} <= paths
    assert all(is_target_file(tmp_path / name, tmp_path) for name in samples)


def test_query_is_allowed_only_at_explicit_query_gold_path(tmp_path: Path) -> None:
    query_gold = tmp_path / "docs" / "poc" / "query-gold"
    query_gold.mkdir(parents=True)
    (query_gold / "acceptance.json").write_text(
        json.dumps(
            {
                QUERY_FIELD: "approved full query",
            }
        ),
        encoding="utf-8",
    )
    assert scan_paths(tmp_path) == []


def test_query_gold_allowlist_still_rejects_article_body_and_vector(tmp_path: Path) -> None:
    query_gold = tmp_path / "docs" / "poc" / "query-gold"
    query_gold.mkdir(parents=True)
    (query_gold / "acceptance.json").write_text(
        json.dumps(
            {
                QUERY_FIELD: "approved full query",
                RAW_HTML_FIELD: "forbidden article body",
                VECTOR_FIELD: [0.1, 0.2],
            }
        ),
        encoding="utf-8",
    )
    assert {label for _path, label in scan_paths(tmp_path)} == {
        "article body",
        "embedding vector",
    }


def test_full_query_is_rejected_outside_explicit_allowlist(tmp_path: Path) -> None:
    query_gold = tmp_path / "docs" / "poc" / "query-gold"
    query_gold.mkdir(parents=True)
    (query_gold / "unapproved.json").write_text(
        json.dumps({QUERY_FIELD: "unapproved full query"}), encoding="utf-8"
    )
    assert scan_paths(tmp_path) == [(Path("docs/poc/query-gold/unapproved.json"), "full query")]


def test_scanner_detects_body_query_and_vector_in_evidence(tmp_path: Path) -> None:
    leaked = "\n".join(
        [
            json.dumps({RAW_HTML_FIELD: "article body"}),
            '{"que' + 'ry": "complete search text"}',
            json.dumps({VECTOR_FIELD: [0.1, 0.2]}),
        ]
    )
    evidence = tmp_path / "docs" / "poc" / "evidence"
    evidence.mkdir(parents=True)
    (evidence / "artifact.custom").write_text(leaked, encoding="utf-8")
    labels = {label for _path, label in scan_paths(tmp_path)}
    assert {"article body", "full query", "embedding vector"} <= labels


def test_scanner_detects_body_query_and_vector_in_execution_log(tmp_path: Path) -> None:
    payload = json.dumps(
        {
            QUERY_FIELD: "logged full query",
            NORMALIZED_CONTENT_FIELD: "logged article body",
            EMBEDDING_FIELD: [0.1, 0.2],
        }
    )
    (tmp_path / "execution.log").write_text(payload, encoding="utf-8")
    assert {label for _path, label in scan_paths(tmp_path)} == {
        "article body",
        "full query",
        "embedding vector",
    }


def test_scanner_excludes_only_allowed_directories_binary_and_basic_xlsx(tmp_path: Path) -> None:
    for directory in (".git", ".venv", "node_modules", "__pycache__"):
        path = tmp_path / directory
        path.mkdir()
        (path / "secret.key").write_text("-----BEGIN " + "PRIVATE KEY-----", encoding="utf-8")
    (tmp_path / "binary.key").write_bytes(b"-----BEGIN " + b"PRIVATE KEY-----\x00binary")
    basic = tmp_path / "docs" / "design" / "basic"
    basic.mkdir(parents=True)
    (basic / "approved.xlsx").write_bytes(b"-----BEGIN " + b"PRIVATE KEY-----")
    assert scan_paths(tmp_path) == []


def test_scanner_accepts_a_single_file_path(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text(
        json.dumps({NORMALIZED_CONTENT_FIELD: "logged article body"}), encoding="utf-8"
    )
    assert scan_paths(log) == [(Path("run.log"), "article body")]

    clean = tmp_path / "clean.log"
    clean.write_text("[OK] wordpress-config-preflight\n", encoding="utf-8")
    assert scan_paths(clean) == []


REVISION_FIELD = "model_" + "revision"
DIGEST_ENVIRONMENT_KEY = "ARBW_EMBEDDING_MODEL_" + "DIGEST"
SAMPLE_DIGEST = "0123456789abcdef" * 4


def test_scanner_detects_a_printed_model_digest_in_an_execution_log(
    tmp_path: Path,
) -> None:
    """The orchestrator scans its own log, so a printed digest must be caught.

    The verifier runs twice per real-machine run and its stdout is the GitHub
    Actions step log. A summary line carrying the Ollama manifest digest is the
    exact leak this rule exists to stop.
    """
    log = tmp_path / "run.log"
    log.write_text(
        f"WORDPRESS_EVIDENCE=verified\n{REVISION_FIELD}={SAMPLE_DIGEST}\n",
        encoding="utf-8",
    )
    assert [label for _path, label in scan_paths(tmp_path)] == ["model digest"]


def test_scanner_detects_a_printed_digest_environment_value(tmp_path: Path) -> None:
    (tmp_path / "run.log").write_text(
        f"{DIGEST_ENVIRONMENT_KEY}={SAMPLE_DIGEST}\n", encoding="utf-8"
    )
    assert [label for _path, label in scan_paths(tmp_path)] == ["model digest"]


def test_scanner_allows_the_configured_marker_and_the_evidence_file(
    tmp_path: Path,
) -> None:
    """Evidence stays on Luna and legitimately pins the revision; the log does not."""
    (tmp_path / "run.log").write_text(
        f"{REVISION_FIELD}=configured\n{DIGEST_ENVIRONMENT_KEY}=configured\n",
        encoding="utf-8",
    )
    (tmp_path / "migration.json").write_text(
        json.dumps({"model_id": "qwen3-embedding:0.6b", REVISION_FIELD: SAMPLE_DIGEST}),
        encoding="utf-8",
    )
    assert scan_paths(tmp_path) == []


def test_scanner_does_not_flag_other_sha256_digests(tmp_path: Path) -> None:
    """content_hash, body_sha256 and chunk_sha256 are legitimate evidence."""
    (tmp_path / "run.log").write_text(
        f"body_sha256={SAMPLE_DIGEST}\nquery_sha256={SAMPLE_DIGEST}\n",
        encoding="utf-8",
    )
    assert scan_paths(tmp_path) == []


def test_approved_n8n_sql_query_is_matched_to_tracked_source_only(tmp_path: Path) -> None:
    """Do not broadly exempt an n8n export from user-query leak detection."""
    sql_dir = tmp_path / "manufacturing" / "sql"
    sql_dir.mkdir(parents=True)
    sql = "SELECT COUNT(*)::text AS known_item_count FROM arbw.article;\n"
    (sql_dir / "sync_known_articles.sql").write_text(sql, encoding="utf-8")
    n8n_dir = tmp_path / "manufacturing" / "n8n"
    n8n_dir.mkdir(parents=True)
    target = n8n_dir / "wf_sync_01_public_rest.json"
    payload = {
        "active": False,
        "nodes": [
            {
                "name": "Read known articles",
                "type": "n8n-nodes-base.postgres",
                "parameters": {QUERY_FIELD: sql},
            }
        ],
    }
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert scan_paths(tmp_path) == []

    payload["nodes"][0]["parameters"][QUERY_FIELD] = "unapproved SQL change"
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_sync_01_public_rest.json"), "full query") in scan_paths(tmp_path)

    payload["nodes"][0]["parameters"][QUERY_FIELD] = sql
    payload["nodes"].append({
        "name": "Unexpected logging node",
        "parameters": {QUERY_FIELD: "private search text"},
    })
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_sync_01_public_rest.json"), "full query") in scan_paths(tmp_path)


def test_approved_n8n_sql_does_not_disable_body_scanning(tmp_path: Path) -> None:
    sql_dir = tmp_path / "manufacturing" / "sql"
    sql_dir.mkdir(parents=True)
    sql = "SELECT 1 AS known_item_count;\n"
    (sql_dir / "sync_known_articles.sql").write_text(sql, encoding="utf-8")
    n8n_dir = tmp_path / "manufacturing" / "n8n"
    n8n_dir.mkdir()
    target = n8n_dir / "wf_sync_01_public_rest.json"
    payload = {
        "nodes": [
            {
                "name": "Read known articles",
                "type": "n8n-nodes-base.postgres",
                "parameters": {QUERY_FIELD: sql},
            }
        ],
        RAW_HTML_FIELD: "private fixture data",
    }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_sync_01_public_rest.json"), "article body") in scan_paths(tmp_path)


def test_n8n_multiple_static_queries_are_exactly_matched(tmp_path: Path) -> None:
    sql_dir = tmp_path / "manufacturing" / "sql"
    sql_dir.mkdir(parents=True)
    data = {
        "Read known articles": ("sync_known_articles.sql", "SELECT 1;\n"),
        "Start sync run": ("sync_begin_run.sql", "INSERT INTO run VALUES ($1);\n"),
        "Process candidate safely": ("sync_process_candidate.sql", "SELECT 1 FROM article WHERE id=$1;\n"),
        "Finish sync run": ("sync_finish_run.sql", "SELECT 1 FROM run WHERE id=$1;\n"),
        "Begin IF02 article": ("n8n_begin_if02_article.sql", "SELECT begin_if02($1);\\n"),
        "Heartbeat IF02 article": ("n8n_heartbeat_if02_article.sql", "SELECT heartbeat($1);\\n"),
        "Finish IF02 article": ("n8n_finish_if02_article.sql", "SELECT finish_if02($1);\\n"),
        "Release failed IF02": ("n8n_release_failed_if02.sql", "SELECT cleanup($1);\\n"),
    }
    for file_name, text in data.values():
        (sql_dir / file_name).write_text(text, encoding="utf-8")
    folder = tmp_path / "manufacturing" / "n8n"
    folder.mkdir(parents=True)
    artifact = folder / "wf_sync_01_public_rest.json"
    payload = {"active": False, "nodes": [
        {"name": name, "type": "n8n-nodes-base.postgres",
         "parameters": {QUERY_FIELD: source}}
        for name, (_file, source) in data.items()
    ]}
    artifact.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert scan_paths(tmp_path) == []

    # A new unapproved query node is still detected.
    payload["nodes"].append({
        "name": "unexpected",
        "type": "n8n-nodes-base.postgres",
        "parameters": {QUERY_FIELD: "private search full text"},
    })
    artifact.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_sync_01_public_rest.json"), "full query") in scan_paths(tmp_path)
    payload["nodes"].pop()

    # Tamper a known node's SQL: even other legitimate queries are NOT masked.
    payload["nodes"][1]["parameters"][QUERY_FIELD] = "unapproved run query"
    artifact.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_sync_01_public_rest.json"), "full query") in scan_paths(tmp_path)
    payload["nodes"][1]["parameters"][QUERY_FIELD] = data["Start sync run"][1]

    # Duplicate names are suspicious, even if the duplicate SQL is approved.
    payload["nodes"].append(dict(payload["nodes"][0]))
    artifact.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_sync_01_public_rest.json"), "full query") in scan_paths(tmp_path)


def test_two_distinct_owner_cleanup_nodes_may_share_exact_source_safely(
    tmp_path: Path,
) -> None:
    """Allow a tracked SQL alias twice, but no third unapproved leak."""
    sql_dir=tmp_path/"manufacturing"/"sql"
    sql_dir.mkdir(parents=True)
    sql="SELECT article_id FROM arbw.finish_if02_article($1,$2,$3,'failed',NULL);\\n"
    (sql_dir/"n8n_release_failed_if02.sql").write_text(sql,encoding="utf-8")
    (sql_dir/"n8n_release_failed_exclusion.sql").write_text(sql,encoding="utf-8")
    folder=tmp_path/"manufacturing"/"n8n"
    folder.mkdir()
    target=folder/"wf_sync_01_public_rest.json"
    nodes=[
        {"name":n,"type":"n8n-nodes-base.postgres",
         "parameters":{QUERY_FIELD:sql}}
        for n in ("Release failed IF02","Release failed exclusion")
    ]
    payload={"active":False,"nodes":nodes}
    target.write_text(json.dumps(payload,indent=2)+"\n",encoding="utf-8")
    assert json.loads(target.read_text(encoding="utf-8"))==payload
    masked=_mask_approved_static_sql(
        target.read_text(encoding="utf-8"),
        Path("manufacturing/n8n/wf_sync_01_public_rest.json"),tmp_path,
    )
    assert QUERY_FIELD not in masked, masked[:650]
    assert scan_paths(tmp_path)==[]

    # One extra full-query field with identical text is not an allowed
    # third node, and must remain visible after masking the two known nodes.
    payload["nodes"].append({
        "name":"unapproved copy","type":"n8n-nodes-base.postgres",
        "parameters":{QUERY_FIELD:sql},
    })
    target.write_text(json.dumps(payload,indent=2)+"\n",encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_sync_01_public_rest.json"),"full query") in scan_paths(tmp_path)



def test_arbw_migration_query_allowance_rejects_any_changed_or_extra_expression(
    tmp_path: Path,
) -> None:
    from arbw_poc.sensitive_scan import MIGRATION_QUERY_EXPRESSIONS

    folder = tmp_path / "manufacturing" / "n8n"
    folder.mkdir(parents=True)
    target = folder / "wf_apply_migrations.json"
    payload = {"nodes": [
        {"name": name, "type": "n8n-nodes-base.postgres",
         "parameters": {QUERY_FIELD: expression}}
        for name, expression in MIGRATION_QUERY_EXPRESSIONS.items()
    ]}
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert scan_paths(tmp_path) == []

    payload["nodes"][0]["parameters"][QUERY_FIELD] = "SELECT private_value FROM secrets;"
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_apply_migrations.json"), "full query") in scan_paths(tmp_path)

    payload["nodes"][0]["parameters"][QUERY_FIELD] = list(MIGRATION_QUERY_EXPRESSIONS.values())[0]
    payload["nodes"].append({"name": "Extra arbitrary query",
                             "type": "n8n-nodes-base.postgres",
                             "parameters": {QUERY_FIELD: "SELECT private_value FROM secrets;"}})
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert (Path("manufacturing/n8n/wf_apply_migrations.json"), "full query") in scan_paths(tmp_path)
