from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from pgvector.psycopg import register_vector
import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from .generation import validate_generation_condition
from .text import Chunk
from .trace import trace_event


@dataclass(frozen=True)
class SearchHit:
    article_id: int
    source_url: str
    title: str
    modified_at: datetime
    chunk_index: int


class Repository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self) -> psycopg.Connection:
        connection = psycopg.connect(self._dsn)
        register_vector(connection)
        return connection

    def replace_article(
        self,
        article_id: int,
        source_url: str,
        title: str,
        category_ids: tuple[int, ...],
        tag_ids: tuple[int, ...],
        modified_at: datetime,
        fetched_at: datetime,
        raw_html: str,
        normalized_content: str,
        logical_blocks: list[str],
        chunks: list[Chunk],
        embeddings: list[list[float]],
        model_id: str,
        model_revision: str,
        dimensions: int,
        request_id: str,
    ) -> None:
        validate_generation_condition(model_id, model_revision, dimensions)
        if len(chunks) != len(embeddings):
            raise ValueError("chunk and embedding counts differ")
        if any(len(embedding) != dimensions for embedding in embeddings):
            raise ValueError("embedding vector dimensions differ from the fixed condition")
        content_hash = sha256(raw_html.encode("utf-8")).hexdigest()
        trace_event(request_id, "repository_replace_started", article_id=article_id)
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO articles (
                      article_id, source_url, title, category_ids, tag_ids, modified_at, fetched_at,
                      content_hash, raw_html, normalized_content, logical_blocks
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET
                      source_url = EXCLUDED.source_url,
                      title = EXCLUDED.title,
                      category_ids = EXCLUDED.category_ids,
                      tag_ids = EXCLUDED.tag_ids,
                      modified_at = EXCLUDED.modified_at,
                      fetched_at = EXCLUDED.fetched_at,
                      content_hash = EXCLUDED.content_hash,
                      raw_html = EXCLUDED.raw_html,
                      normalized_content = EXCLUDED.normalized_content,
                      logical_blocks = EXCLUDED.logical_blocks
                    """,
                    (
                        article_id,
                        source_url,
                        title,
                        list(category_ids),
                        list(tag_ids),
                        modified_at,
                        fetched_at,
                        content_hash,
                        raw_html,
                        normalized_content,
                        Jsonb(logical_blocks),
                    ),
                )
                cursor.execute("DELETE FROM chunks WHERE article_id = %s", (article_id,))
                cursor.executemany(
                    """
                    INSERT INTO chunks (
                      article_id, chunk_index, start_offset, end_offset, content, content_hash,
                      model_id, model_revision, embedding
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            article_id,
                            chunk.index,
                            chunk.start_offset,
                            chunk.end_offset,
                            chunk.content,
                            chunk.content_hash,
                            model_id,
                            model_revision,
                            embedding,
                        )
                        for chunk, embedding in zip(chunks, embeddings, strict=True)
                    ],
                )
        trace_event(request_id, "repository_replace_completed", article_id=article_id)

    def delete_article(self, article_id: int, request_id: str) -> None:
        """Delete one temporary article and its derived chunks atomically."""
        trace_event(request_id, "repository_delete_started", article_id=article_id)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM chunks WHERE article_id = %s", (article_id,))
            cursor.execute("DELETE FROM articles WHERE article_id = %s", (article_id,))
        trace_event(request_id, "repository_delete_completed", article_id=article_id)

    def search(
        self,
        embedding: list[float],
        limit: int,
        model_id: str,
        model_revision: str,
        dimensions: int,
        request_id: str,
    ) -> list[SearchHit]:
        validate_generation_condition(model_id, model_revision, dimensions)
        if len(embedding) != dimensions:
            raise ValueError("query vector dimensions differ from the fixed condition")
        query_vector = np.asarray(embedding, dtype=np.float32)
        trace_event(request_id, "repository_search_started", applied_limit=limit)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.article_id, a.source_url, a.title, a.modified_at, c.chunk_index
                FROM chunks c
                JOIN articles a USING (article_id)
                WHERE c.model_id = %s AND c.model_revision = %s
                ORDER BY c.embedding <=> %s
                LIMIT %s
                """,
                (model_id, model_revision, query_vector, limit),
            )
            hits = [SearchHit(*row) for row in cursor.fetchall()]
        trace_event(request_id, "repository_search_completed", result_count=len(hits))
        return hits

    def search_subset(
        self,
        embedding: list[float],
        limit: int,
        model_id: str,
        model_revision: str,
        dimensions: int,
        article_ids: tuple[int, ...],
        request_id: str,
    ) -> list[SearchHit]:
        """Search only a fixed experiment corpus without changing normal search."""
        validate_generation_condition(model_id, model_revision, dimensions)
        if len(embedding) != dimensions:
            raise ValueError("query vector dimensions differ from the fixed condition")
        if not article_ids:
            raise ValueError("article_ids must not be empty")
        query_vector = np.asarray(embedding, dtype=np.float32)
        trace_event(request_id, "repository_subset_search_started", applied_limit=limit)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.article_id, a.source_url, a.title, a.modified_at, c.chunk_index
                FROM chunks c
                JOIN articles a USING (article_id)
                WHERE c.model_id = %s
                  AND c.model_revision = %s
                  AND c.article_id = ANY(%s)
                ORDER BY c.embedding <=> %s
                LIMIT %s
                """,
                (model_id, model_revision, list(article_ids), query_vector, limit),
            )
            hits = [SearchHit(*row) for row in cursor.fetchall()]
        trace_event(request_id, "repository_subset_search_completed", result_count=len(hits))
        return hits
