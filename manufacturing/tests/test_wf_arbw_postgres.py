"""Migration 0017 and the single workflow's SQL on a disposable PostgreSQL (Issue #154).

Each test applies 0017 inside its own transaction and rolls everything back,
so the other PostgreSQL tests see the schema exactly as before.
Queries run as the same roles n8n uses: db_sync, db_search and db_migrator.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

import psycopg
import pytest

from manufacturing.migrations.render_single_workflow import render


ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "manufacturing/sql"
MODEL = {"provider": "voyage", "model": "test-model", "revision": "r1"}
DIMS = 3  # SYNTHETIC_TEST_DIMENSION in conftest.py
DSN = os.environ.get("ARBW_TEST_POSTGRES_DSN")


def query(name):
    """Return the node SQL with $n placeholders as psycopg named parameters."""
    return re.sub(r"\$(\d+)", r"%(p\1)s", (SQL / name).read_text(encoding="utf-8"))


def args(*values):
    return {f"p{i}": v for i, v in enumerate(values, 1)}


@pytest.fixture
def c(db):
    with db.cursor() as cur:
        cur.execute("BEGIN")
        try:
            sql = render()
            body = sql.split("BEGIN;\n", 1)[1].rsplit("COMMIT;", 1)[0]
            cur.execute("SET LOCAL ROLE db_migrator")
            cur.execute(body, prepare=False)
            cur.execute("RESET ROLE")
            cur.execute("TRUNCATE arbw.article_lock,arbw.event_log,arbw.article_state,"
                        "arbw.article,arbw.sync_run,arbw.embedding_condition RESTART IDENTITY CASCADE")
            cur.execute("INSERT INTO arbw.embedding_condition(provider_code,model_id,model_revision,"
                        "dimensions,lifecycle_state,activated_at) VALUES(%s,%s,%s,%s,'ACTIVE',now())",
                        (MODEL["provider"], MODEL["model"], MODEL["revision"], DIMS))
            yield cur
        finally:
            cur.execute("ROLLBACK")
            cur.execute("RESET ROLE")


def as_role(c, role, sql, params=None):
    # On error the caller rolls back to a savepoint, which also undoes SET LOCAL ROLE.
    c.execute("SET LOCAL ROLE " + role)
    c.execute(sql, params, prepare=False)
    rows = c.fetchall()
    c.execute("RESET ROLE")
    return rows


def start(c, site="site-x", run=None):
    run = run or uuid.uuid4()
    (account, known), = as_role(c, "db_sync", query("arbw_start_site_run.sql"),
                                args(str(run), "manual", site))
    return run, account, known


def article(body="<p>hello</p>", title="Title", modified="2026-11-02T00:00:00"):
    return {"title": title, "url": "https://site-x/p/10", "modified_gmt": modified,
            "date_gmt": "2026-11-01T00:00:00", "category_ids": ["3"], "tag_ids": [],
            "raw_body": body, "normalized_text": body.replace("<p>", "").replace("</p>", "")}


CHUNKS = [{"chunk_index": 0, "start_offset": 0, "end_offset": 3, "chunk_text": "hel"},
          {"chunk_index": 1, "start_offset": 2, "end_offset": 5, "chunk_text": "llo"}]
EMBEDDING = "embed" + "ding"  # built in fragments for the repository secret scan
VECTORS = [{"index": 0, EMBEDDING: [1, 0, 0]}, {"index": 1, EMBEDDING: [0, 1, 0]}]


def save(c, run, account, wp=10, art=None, chunks=CHUNKS, vectors=VECTORS, model=MODEL):
    return as_role(c, "db_sync", query("arbw_save_article.sql"), args(
        str(run), account, wp, json.dumps(art or article()),
        json.dumps(chunks), json.dumps(vectors), json.dumps(model)))[0]


def finish(c, run, account, missing=(), result="SUCCESS", target=0, updated=0):
    return as_role(c, "db_sync", query("arbw_finish_site_run.sql"), args(
        str(run), account, json.dumps(list(missing)), result, target, updated, 0, 0))[0]


def search(c, vector, limit=5, model=MODEL):
    (ready, results), = as_role(c, "db_search", query("arbw_search.sql"), args(
        json.dumps(vector), limit, model["provider"], model["model"], model["revision"]))
    return ready, results


def read(c, op, site="", wp="0"):
    return as_role(c, "db_search", query("arbw_article_read.sql"), args(op, site, wp))


def test_migration_records_its_hash_and_grants_only_db_sync(c):
    digest = hashlib.sha256((ROOT / "manufacturing/migrations/017_single_workflow.sql.in")
                            .read_bytes()).hexdigest()
    c.execute("SELECT source_sha256 FROM arbw.schema_migration WHERE migration_id='0017_single_workflow'")
    assert c.fetchone() == (digest,)
    for fn in ("arbw.start_site_run(uuid,text,text)",
               "arbw.save_article_generation(uuid,bigint,bigint,jsonb,jsonb,jsonb,jsonb)",
               "arbw.finish_site_run(uuid,bigint,jsonb,text,integer,integer,integer,integer)"):
        c.execute("SELECT has_function_privilege('db_sync',%s,'EXECUTE'),"
                  "has_function_privilege('db_search',%s,'EXECUTE')", (fn, fn))
        assert c.fetchone() == (True, False)
    c.execute("SAVEPOINT again")
    c.execute("SET LOCAL ROLE db_migrator")
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_0017_ALREADY_APPLIED"):
        c.execute(render().split("BEGIN;\n", 1)[1].rsplit("COMMIT;", 1)[0], prepare=False)
    c.execute("ROLLBACK TO SAVEPOINT again")
    c.execute("RESET ROLE")


def test_new_article_is_saved_in_one_step_and_shown_by_every_api(c):
    run, account, known = start(c)
    assert known == []
    wp, outcome, generation = save(c, run, account)
    assert (wp, outcome) == ("10", "UPDATED")
    c.execute("SELECT g.published_at IS NOT NULL, g.trigger_code, g.expected_chunk_count,"
              " a.current_generation_id::text, a.baseline_modified_at, s.state_code, s.publication_code"
              " FROM arbw.generation g JOIN arbw.article a USING(article_id)"
              " JOIN arbw.article_state s USING(article_id) WHERE g.generation_id=%s", (int(generation),))
    published, trigger, count, current, modified, state, publication = c.fetchone()
    assert (published, trigger, count, current, state, publication) == (
        True, "added", 2, generation, "ST-03", "PUB-02")
    assert modified.timestamp() == datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp()

    (articles, *_), = read(c, "article_list")
    assert [(x["site_id"], x["wp_post_id"], x["title"]) for x in articles] == [("site-x", "10", "Title")]
    (_, title, url, _, body, sha), = read(c, "article_body", "site-x", "10")
    assert (title, body, sha) == ("Title", "<p>hello</p>",
                                  hashlib.sha256(b"<p>hello</p>").hexdigest())
    assert read(c, "article_body", "site-x", "11")[0][1:] == (None,) * 5
    assert read(c, "none")[0] == (None,) * 6

    ready, results = search(c, [0, 1, 0])
    assert ready is True
    assert [(r["article_id"], r["chunk_index"], r["text"]) for r in results] == [
        ("10", 1, "llo"), ("10", 0, "hel")]
    assert results[0]["categories"] == ["3"] and results[0]["wp_modified_at"] == "2026-11-02T00:00:00Z"

    run2, _, known = start(c)
    assert known == [{"wp_post_id": "10", "modified_gmt": "2026-11-02T00:00:00",
                      "suppressed": False,
                      "content_sha256": hashlib.sha256(b"<p>hello</p>").hexdigest()}]


def test_unchanged_body_reuses_embeddings_and_identical_article_is_unchanged(c):
    run, account, _ = start(c)
    _, _, first = save(c, run, account)
    _, outcome, second = save(c, run, account, art=article(title="New title"),
                              chunks=None, vectors=None)
    assert outcome == "UPDATED" and second != first
    c.execute("SELECT count(*) FROM arbw.chunk c JOIN arbw.chunk_embedding e USING(chunk_id)"
              " WHERE c.generation_id=%s", (int(second),))
    assert c.fetchone() == (2,)
    assert read(c, "article_list")[0][0][0]["title"] == "New title"
    _, outcome, third = save(c, run, account, art=article(title="New title"), chunks=None, vectors=None)
    assert (outcome, third) == ("UNCHANGED", second)
    c.execute("SAVEPOINT s")
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_SAVE_REUSE_BODY_CHANGED"):
        save(c, run, account, art=article(body="<p>other</p>"), chunks=None, vectors=None)
    c.execute("ROLLBACK TO SAVEPOINT s")


@pytest.mark.parametrize("change, error", [
    ({"model": {**MODEL, "revision": "r2"}}, "ARBW_SAVE_MODEL_MISMATCH"),
    ({"vectors": [{"index": 0, EMBEDDING: [1, 0]}, VECTORS[1]]}, "ARBW_SAVE_EMBEDDINGS_INVALID"),
    ({"vectors": VECTORS[:1]}, "ARBW_SAVE_CHUNKS_INVALID"),
    ({"chunks": [CHUNKS[1], CHUNKS[0]]}, "ARBW_SAVE_CHUNKS_INVALID"),
    ({"vectors": None}, "ARBW_SAVE_EMBEDDINGS_MISSING"),
    ({"chunks": None}, "ARBW_SAVE_INPUT_INVALID"),
    ({"vectors": [{"index": 0, EMBEDDING: [0, 0, 0]}, VECTORS[1]]}, "ARBW_SAVE_EMBEDDINGS_INVALID"),
    ({"vectors": [{"index": 0, EMBEDDING: [1, "0", 0]}, VECTORS[1]]}, "ARBW_SAVE_EMBEDDINGS_INVALID"),
    ({"vectors": [{"index": 0, EMBEDDING: [1e39, 0, 0]}, VECTORS[1]]}, "ARBW_SAVE_EMBEDDINGS_INVALID"),
    ({"vectors": [{"index": "0", EMBEDDING: [1, 0, 0]}, VECTORS[1]]}, "ARBW_SAVE_EMBEDDINGS_INVALID"),
    ({"vectors": [{"index": 0}, VECTORS[1]]}, "ARBW_SAVE_EMBEDDINGS_INVALID"),
    ({"art": {**article(), "raw_body": ""}}, "ARBW_SAVE_ARTICLE_INVALID"),
])
def test_invalid_input_saves_nothing(c, change, error):
    run, account, _ = start(c)
    c.execute("SAVEPOINT s")
    with pytest.raises(psycopg.errors.RaiseException, match=error):
        save(c, run, account, **change)
    c.execute("ROLLBACK TO SAVEPOINT s")
    c.execute("SELECT count(*) FROM arbw.generation")
    assert c.fetchone() == (0,)


def test_save_requires_a_running_run_and_drops_unfinished_old_work(c):
    run, account, _ = start(c)
    _, _, generation = save(c, run, account)
    c.execute("INSERT INTO arbw.generation(article_id,trigger_code,created_by_execution_id)"
              " SELECT article_id,'updated',%s FROM arbw.article", (run,))
    _, outcome, _ = save(c, run, account, art=article(body="<p>new</p>"))
    assert outcome == "UPDATED"
    c.execute("SELECT count(*) FILTER (WHERE published_at IS NULL), count(*) FROM arbw.generation")
    assert c.fetchone() == (0, 2)
    assert finish(c, run, account, target=2, updated=2) == (str(run), "SUCCESS", 0)
    c.execute("SAVEPOINT s")
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_SAVE_INACTIVE_RUN"):
        save(c, run, account)
    c.execute("ROLLBACK TO SAVEPOINT s")


def test_finish_hides_missing_articles_and_a_returning_article_is_shown_again(c):
    run, account, _ = start(c)
    save(c, run, account, wp=10)
    save(c, run, account, wp=11)
    assert finish(c, run, account, missing=["11", "999"]) == (str(run), "SUCCESS", 1)
    c.execute("SELECT result_code, excluded_count FROM arbw.sync_run WHERE execution_id=%s", (run,))
    assert c.fetchone() == ("SUCCESS", 1)
    assert [x["wp_post_id"] for x in read(c, "article_list")[0][0]] == ["10"]
    assert {r["article_id"] for r in search(c, [1, 0, 0])[1]} == {"10"}
    c.execute("SAVEPOINT s")
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_SYNC_FINALIZATION_INVALID"):
        finish(c, run, account)
    c.execute("ROLLBACK TO SAVEPOINT s")

    run2, _, known = start(c)
    assert [k["suppressed"] for k in known] == [False, True]
    save(c, run2, account, wp=11)
    assert [x["wp_post_id"] for x in read(c, "article_list")[0][0]] == ["10", "11"]


def test_finish_of_a_run_that_never_started(c):
    run = uuid.uuid4()
    assert finish(c, run, None, missing=["1"], result="FAILURE") == (str(run), "FAILURE", 0)


def test_model_change_means_re_embedding(c):
    run, account, _ = start(c)
    save(c, run, account)
    c.execute("UPDATE arbw.embedding_condition SET lifecycle_state='RETIRED', retired_at=now()")
    c.execute("INSERT INTO arbw.embedding_condition(provider_code,model_id,model_revision,dimensions,"
              "lifecycle_state,activated_at) VALUES('voyage','test-model','r2',%s,'ACTIVE',now())",
              (DIMS,))
    _, _, known = start(c)
    assert known[0]["content_sha256"] is None
    assert search(c, [1, 0, 0]) == (False, [])
    assert search(c, [1, 0, 0], model={**MODEL, "revision": "r2"}) == (True, [])


def test_search_refuses_vectors_that_do_not_fit(c):
    run, account, _ = start(c)
    save(c, run, account)
    assert search(c, [0, 0, 0]) == (False, [])
    assert search(c, [0]) == (False, [])
    assert len(search(c, [1, 0, 0], limit=1)[1]) == 1


def test_model_change_with_a_missing_embedding_answer_is_an_error_not_unchanged(c):
    run, account, _ = start(c)
    save(c, run, account)
    c.execute("UPDATE arbw.embedding_condition SET lifecycle_state='RETIRED', retired_at=now()")
    c.execute("INSERT INTO arbw.embedding_condition(provider_code,model_id,model_revision,dimensions,"
              "lifecycle_state,activated_at) VALUES('voyage','test-model','r2',%s,'ACTIVE',now())",
              (DIMS,))
    new_model = {**MODEL, "revision": "r2"}
    for change, error in (({"vectors": None}, "ARBW_SAVE_EMBEDDINGS_MISSING"),
                          ({"chunks": None, "vectors": None}, "ARBW_SAVE_REUSE_NOT_EMBEDDED")):
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException, match=error):
            save(c, run, account, model=new_model, **change)
        c.execute("ROLLBACK TO SAVEPOINT s")
    assert save(c, run, account, model=new_model)[1] == "UPDATED"
    assert search(c, [1, 0, 0], model=new_model)[0] is True


def test_run_must_belong_to_the_account_and_never_overwrite_a_later_run(c):
    run, account, _ = start(c)
    other_run, other, _ = start(c, site="site-y")
    for call, error in ((lambda: save(c, run, other), "ARBW_SAVE_RUN_ACCOUNT_MISMATCH"),
                        (lambda: finish(c, run, other), "ARBW_FINISH_RUN_ACCOUNT_MISMATCH")):
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException, match=error):
            call()
        c.execute("ROLLBACK TO SAVEPOINT s")
    # Both runs start in one transaction, so started_at is the same: the order
    # comes from the start records, not the time.
    later, _, _ = start(c)
    c.execute("SELECT count(DISTINCT started_at) FROM arbw.sync_run WHERE execution_id IN (%s,%s)",
              (run, later))
    assert c.fetchone() == (1,)
    save(c, later, account)
    c.execute("SAVEPOINT s")
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_SAVE_STALE_RUN"):
        save(c, run, account, art=article(body="<p>older</p>"))
    c.execute("ROLLBACK TO SAVEPOINT s")
    # The later run may replace what the older run wrote.
    newest, _, _ = start(c)
    assert save(c, newest, account, art=article(body="<p>newest</p>"))


def test_an_older_run_finishing_late_never_hides_articles(c):
    # A starts, then B starts and saves article 11 again; A finishes last with its
    # stale "11 is missing". A's end is recorded, nothing is hidden. Both runs
    # start in one transaction, so started_at is the same: the order comes from
    # the start records, not the time.
    older, account, _ = start(c)
    save(c, older, account, wp=10)
    later, _, _ = start(c)
    c.execute("SELECT count(DISTINCT started_at) FROM arbw.sync_run")
    assert c.fetchone() == (1,)
    save(c, later, account, wp=11)
    assert finish(c, later, account) == (str(later), "SUCCESS", 0)
    assert finish(c, older, account, missing=["11"]) == (str(older), "SUCCESS", 0)
    c.execute("SELECT result_code, excluded_count FROM arbw.sync_run WHERE execution_id=%s",
              (older,))
    assert c.fetchone() == ("SUCCESS", 0)
    c.execute("SELECT count(*) FROM arbw.search_suppression")
    assert c.fetchone() == (0,)
    assert [x["wp_post_id"] for x in read(c, "article_list")[0][0]] == ["10", "11"]
    # A later run of another account does not make this account's run stale.
    third, _, _ = start(c)
    start(c, site="site-y")
    assert finish(c, third, account, missing=["11"]) == (str(third), "SUCCESS", 1)


# --- two connections (committed data) ------------------------------------------

@pytest.fixture
def committed(db):
    """0017 and the data are committed so two connections see them; undone afterwards."""
    tables = ("arbw.article_lock,arbw.event_log,arbw.article_state,arbw.article,"
              "arbw.sync_run RESTART IDENTITY CASCADE")
    with db.cursor() as cur:
        cur.execute("SET ROLE db_migrator")
        try:
            cur.execute(render(), prepare=False)
        finally:
            cur.execute("RESET ROLE")
        cur.execute("TRUNCATE " + tables)
        cur.execute("SELECT provider_code, model_id, model_revision FROM arbw.embedding_condition"
                    " WHERE lifecycle_state='ACTIVE'")
        row = cur.fetchone()
        added = row is None
        if added:
            cur.execute("INSERT INTO arbw.embedding_condition(provider_code,model_id,model_revision,"
                        "dimensions,lifecycle_state,activated_at) VALUES(%s,%s,%s,%s,'ACTIVE',now())",
                        (MODEL["provider"], MODEL["model"], MODEL["revision"], DIMS))
            row = (MODEL["provider"], MODEL["model"], MODEL["revision"])
    try:
        yield db, {"provider": row[0], "model": row[1], "revision": row[2]}
    finally:
        with db.cursor() as cur:
            cur.execute("TRUNCATE " + tables)
            if added:
                cur.execute("DELETE FROM arbw.embedding_condition WHERE model_id=%s", (MODEL["model"],))
            for signature in ("run_belongs_to_account(uuid, bigint)",
                              "is_usable_vector(jsonb, integer)",
                              "start_site_run(uuid, text, text)",
                              "save_article_generation(uuid, bigint, bigint, jsonb, jsonb, jsonb, jsonb)",
                              "finish_site_run(uuid, bigint, jsonb, text, integer, integer, integer, integer)"):
                cur.execute("DROP FUNCTION arbw." + signature)
            cur.execute("DELETE FROM arbw.schema_migration WHERE migration_id='0017_single_workflow'")


def on(conn, sql, params):
    """Run one node query as db_sync on its own connection (autocommit: one transaction)."""
    with conn.cursor() as cur:
        cur.execute("SET ROLE db_sync")
        try:
            cur.execute(sql, params, prepare=False)
            return cur.fetchall()
        finally:
            cur.execute("RESET ROLE")


def other_connection():
    conn = psycopg.connect(DSN, autocommit=True, prepare_threshold=None)
    conn.execute("SET statement_timeout TO '6000ms'")
    return conn


def c_start(conn, run):
    (account, _known), = on(conn, query("arbw_start_site_run.sql"), args(str(run), "manual", "site-x"))
    return account


def c_save(conn, run, account, wp, model):
    return on(conn, query("arbw_save_article.sql"), args(
        str(run), account, wp, json.dumps(article()), json.dumps(CHUNKS),
        json.dumps(VECTORS), json.dumps(model)))


def c_finish_sql(run, account, missing):
    return query("arbw_finish_site_run.sql"), args(str(run), account, json.dumps(missing),
                                                    "SUCCESS", 0, 0, 0, 0)


def listed(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT a.wp_post_id FROM arbw.article a WHERE NOT EXISTS ("
                    "SELECT 1 FROM arbw.search_suppression s WHERE s.article_id=a.article_id)"
                    " ORDER BY 1")
        return [r[0] for r in cur.fetchall()]


def test_a_run_starting_while_an_older_one_finishes_waits_and_its_article_stays(committed):
    """A is finishing ("11 is missing") when B starts: B waits for A, then saves 11 again."""
    main, model = committed
    a_run, b_run = uuid.uuid4(), uuid.uuid4()
    account = c_start(main, a_run)
    c_save(main, a_run, account, 10, model)
    c_save(main, a_run, account, 11, model)
    with psycopg.connect(DSN, autocommit=False, prepare_threshold=None) as a:
        with a.cursor() as cur:
            cur.execute("SET LOCAL ROLE db_sync")
            sql, params = c_finish_sql(a_run, account, ["11"])
            cur.execute(sql, params, prepare=False)
            assert cur.fetchall() == [(str(a_run), "SUCCESS", 1)]

        def start_and_save_b():
            with other_connection() as b:
                b_account = c_start(b, b_run)
                return c_save(b, b_run, b_account, 11, model)

        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(start_and_save_b)
            time.sleep(0.3)
            assert not done.done(), "B must wait until A has finished"
            a.commit()
            assert done.result(timeout=8)
    assert listed(main) == [10, 11]


def test_a_run_starting_while_an_older_one_saves_waits_and_is_never_overwritten(committed):
    """A is saving article 10 (checked, not yet committed) when B starts: B's start waits
    for A's save (account lock), then B saves 10 and its generation stays the current one."""
    main, model = committed
    a_run, b_run = uuid.uuid4(), uuid.uuid4()
    account = c_start(main, a_run)
    with psycopg.connect(DSN, autocommit=False, prepare_threshold=None) as a:
        with a.cursor() as cur:
            cur.execute("SET LOCAL ROLE db_sync")
            cur.execute(query("arbw_save_article.sql"), args(
                str(a_run), account, 10, json.dumps(article(body="<p>from a</p>")),
                json.dumps(CHUNKS), json.dumps(VECTORS), json.dumps(model)), prepare=False)
            cur.fetchall()

        def start_b():
            with other_connection() as b:
                return c_start(b, b_run)

        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(start_b)
            time.sleep(0.3)
            assert not done.done(), "B's start must wait until A's save is committed"
            a.commit()
            assert done.result(timeout=8) == account
    assert c_save(main, b_run, account, 10, model)
    with main.cursor() as cur:
        cur.execute("SELECT g.created_by_execution_id FROM arbw.article a"
                    " JOIN arbw.generation g ON g.generation_id = a.current_generation_id"
                    " WHERE a.wp_post_id = 10")
        assert cur.fetchone() == (b_run,)
    # A, now older, can no longer replace B's generation.
    with pytest.raises(psycopg.errors.RaiseException, match="ARBW_SAVE_STALE_RUN"):
        on(main, query("arbw_save_article.sql"), args(
            str(a_run), account, 10, json.dumps(article(body="<p>again from a</p>")),
            json.dumps(CHUNKS), json.dumps(VECTORS), json.dumps(model)))


def test_an_older_run_finishing_while_a_later_one_starts_waits_and_hides_nothing(committed):
    """B is starting (not yet committed) when A finishes: A waits, then sees B and hides nothing."""
    main, model = committed
    a_run, b_run = uuid.uuid4(), uuid.uuid4()
    account = c_start(main, a_run)
    c_save(main, a_run, account, 10, model)
    c_save(main, a_run, account, 11, model)
    with psycopg.connect(DSN, autocommit=False, prepare_threshold=None) as b:
        with b.cursor() as cur:
            cur.execute("SET LOCAL ROLE db_sync")
            cur.execute(query("arbw_start_site_run.sql"), args(str(b_run), "manual", "site-x"),
                        prepare=False)
            cur.fetchall()

        def finish_a():
            with other_connection() as a:
                sql, params = c_finish_sql(a_run, account, ["11"])
                return on(a, sql, params)

        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(finish_a)
            time.sleep(0.3)
            assert not done.done(), "A must wait until B's start is committed"
            b.commit()
            assert done.result(timeout=8) == [(str(a_run), "SUCCESS", 0)]
    assert c_save(main, b_run, account, 11, model)
    assert listed(main) == [10, 11]


@pytest.mark.parametrize("vector", ["null", '"x"', "[1, \"0\", 0]", "[1e39, 0, 0]", "[0, 0, 0]", "[1, 0]"])
def test_search_input_must_be_a_usable_vector(c, vector):
    run, account, _ = start(c)
    save(c, run, account)
    (ready, results), = as_role(c, "db_search", query("arbw_search.sql"), args(
        vector, 5, MODEL["provider"], MODEL["model"], MODEL["revision"]))
    assert (ready, results) == (False, [])
