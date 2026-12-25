"""Isolated PostgreSQL test fixture using the *real* WBS-DATA-01 migration.

No production DB is ever contacted. GitHub CI creates an ephemeral pgvector
container; its synthetic dimension (3) is TEST ONLY and never an adopted config.
"""
from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg import sql
import pytest

from manufacturing.migrations.render_initial_schema import render
from manufacturing.migrations.render_candidate_lifecycle import render as render_candidate
from manufacturing.migrations.render_if02_lifecycle import render as render_if02
from manufacturing.migrations.render_resume_tx05 import render as render_resume_tx05
from manufacturing.migrations.render_tx05_hardening import render as render_tx05_hardening
from manufacturing.migrations.render_tx06_embeddings import render as render_tx06_embeddings
from manufacturing.migrations.render_tx07_publication import render as render_tx07_publication
from manufacturing.migrations.render_tx08_tx09_exclusion import render as render_exclusion
from manufacturing.migrations.render_safe_candidate_failure import render as render_safe_failure
from manufacturing.migrations.render_tx11_successor import render as render_tx11_successor
from manufacturing.migrations.render_multi_site import render as render_multi_site
from manufacturing.migrations.render_retry_public_list import render as render_0012
from manufacturing.migrations.render_sync_outcome_events import render as render_0013
from manufacturing.migrations.render_tx06_condition_lock import render as render_0014
from manufacturing.migrations.render_article_keyword import render as render_0015
from manufacturing.migrations.render_article_api import render as render_0016


DSN = os.environ.get("ARBW_TEST_POSTGRES_DSN")
SYNTHETIC_TEST_DIMENSION = "3"


@pytest.fixture(scope="session")
def db():
    if not DSN:
        pytest.skip("isolated PostgreSQL pgvector fixture not configured")
    with psycopg.connect(DSN, autocommit=True, prepare_threshold=None) as conn:
        with conn.cursor() as cur:
            # These principals exist ONLY inside the disposable CI database.
            # No passwords, network endpoints, or production grants are copied.
            for name in ("db_owner", "db_migrator", "db_sync", "db_search",
                         "db_monitor", "db_backup"):
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,))
                if cur.fetchone() is None:
                    cur.execute(
                        sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(name))
                    )
            cur.execute("GRANT db_owner TO db_migrator")
            cur.execute(
                sql.SQL("GRANT CREATE ON DATABASE {} TO db_owner").format(
                    sql.Identifier(conn.info.dbname)
                )
            )
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
            cur.execute("DROP SCHEMA IF EXISTS arbw CASCADE")
            cur.execute("SET ROLE db_migrator")
            try:
                cur.execute(render(SYNTHETIC_TEST_DIMENSION), prepare=False)
                # Initial build and subsequent function installation are
                # distinct versioned migrations with separate SHA records.
                cur.execute(render_candidate(), prepare=False)
                cur.execute(render_if02(), prepare=False)
                cur.execute(render_resume_tx05(), prepare=False)
                cur.execute(render_tx05_hardening(), prepare=False)
                cur.execute(render_tx06_embeddings(), prepare=False)
                cur.execute(render_tx07_publication(), prepare=False)
                cur.execute(render_exclusion(), prepare=False)
                cur.execute(render_safe_failure(), prepare=False)
                cur.execute(render_tx11_successor(), prepare=False)
                cur.execute(render_multi_site(), prepare=False)
                cur.execute(render_0012(), prepare=False)
                cur.execute(render_0013(), prepare=False)
                cur.execute(render_0014(), prepare=False)
                cur.execute(render_0015(), prepare=False)
                cur.execute(render_0016(), prepare=False)
            finally:
                cur.execute("RESET ROLE")
            cur.execute("SELECT arbw.resolve_account_id('fixture-default')")
            assert cur.fetchone() == (1,)
        try:
            yield conn
        finally:
            with conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS arbw CASCADE")
