CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS articles (
    article_id bigint PRIMARY KEY,
    source_url text NOT NULL,
    title text NOT NULL,
    category_ids bigint[] NOT NULL DEFAULT '{}',
    tag_ids bigint[] NOT NULL DEFAULT '{}',
    modified_at timestamptz NOT NULL,
    content_hash char(64) NOT NULL,
    raw_html text NOT NULL,
    normalized_content text NOT NULL,
    logical_blocks jsonb NOT NULL,
    fetched_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE articles ADD COLUMN IF NOT EXISTS category_ids bigint[] NOT NULL DEFAULT '{}';
ALTER TABLE articles ADD COLUMN IF NOT EXISTS tag_ids bigint[] NOT NULL DEFAULT '{}';
ALTER TABLE articles ADD COLUMN IF NOT EXISTS raw_html text NOT NULL DEFAULT '';
ALTER TABLE articles ADD COLUMN IF NOT EXISTS logical_blocks jsonb NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS chunks (
    article_id bigint NOT NULL REFERENCES articles(article_id) ON DELETE CASCADE,
    chunk_index integer NOT NULL,
    start_offset integer NOT NULL,
    end_offset integer NOT NULL,
    content text NOT NULL,
    content_hash char(64) NOT NULL,
    model_id text NOT NULL,
    model_revision char(64) NOT NULL,
    embedding vector(1024) NOT NULL,
    PRIMARY KEY (article_id, chunk_index, model_revision)
);

CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw
ON chunks USING hnsw (embedding vector_cosine_ops);

-- Ollama identifies a model by its full 64-character manifest digest, so the
-- column that held a 40-character Hugging Face commit SHA is widened.
--
-- Nothing is deleted here. This file is applied by configure_database.sh, which
-- the orchestrator runs before the migration batch and therefore before the
-- Ollama preflight. Removing the existing rows at this point would destroy the
-- index while kuro-pc might still be unreachable, the model absent or the digest
-- mismatched, leaving no index and no new one to replace it.
--
-- Rows written under the previous generation condition are inert instead of
-- absent: every search is filtered on model_id and model_revision, and the chunk
-- primary key includes model_revision, so a stale row can neither be returned
-- under the new condition nor collide with the row that replaces it. The
-- re-index step removes every revision of the article it rewrites, and it only
-- runs once the preflight has resolved the model identity.
ALTER TABLE chunks ALTER COLUMN model_revision TYPE char(64);
