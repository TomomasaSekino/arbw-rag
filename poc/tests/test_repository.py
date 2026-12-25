from datetime import datetime, timezone

import pytest

import arbw_poc.repository as repository_module
from arbw_poc.generation import GenerationConditionMismatch
from arbw_poc.repository import Repository


MODEL_ID = "qwen3-embedding:0.6b"
MODEL_REVISION = "9999999999999999999999999999999999999999999999999999999999999999"


class FakeCursor:
    def __init__(self):
        self.statement = ""
        self.parameters = ()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, parameters):
        self.statement = statement
        self.parameters = parameters

    def fetchall(self):
        return [
            (
                1,
                "https://example.invalid/1",
                "title",
                datetime(2026, 9, 1, tzinfo=timezone.utc),
                0,
            )
        ]


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor


def test_search_filters_fixed_generation_and_hides_distance(monkeypatch) -> None:
    connection = FakeConnection()
    monkeypatch.setattr(repository_module.psycopg, "connect", lambda _dsn: connection)
    monkeypatch.setattr(repository_module, "register_vector", lambda _connection: None)
    monkeypatch.setattr(repository_module, "trace_event", lambda *_args, **_kwargs: None)
    hits = Repository("postgresql://example").search(
        [0.0] * 1024, 5, MODEL_ID, MODEL_REVISION, 1024, "request-1"
    )
    assert connection.fake_cursor.parameters[0] == MODEL_ID
    assert connection.fake_cursor.parameters[1] == MODEL_REVISION
    assert connection.fake_cursor.parameters[3] == 5
    assert "AS distance" not in connection.fake_cursor.statement
    assert hits[0].modified_at == datetime(2026, 9, 1, tzinfo=timezone.utc)
    assert not hasattr(hits[0], "distance")


def test_search_model_mismatch_is_rejected_before_connection(monkeypatch) -> None:
    monkeypatch.setattr(
        repository_module.psycopg,
        "connect",
        lambda _dsn: (_ for _ in ()).throw(AssertionError("must not connect")),
    )
    with pytest.raises(GenerationConditionMismatch):
        Repository("postgresql://example").search(
            [0.0] * 1024, 5, "different/model", MODEL_REVISION, 1024, "request-1"
        )


def test_search_vector_dimension_is_rejected_before_connection(monkeypatch) -> None:
    monkeypatch.setattr(
        repository_module.psycopg,
        "connect",
        lambda _dsn: (_ for _ in ()).throw(AssertionError("must not connect")),
    )
    with pytest.raises(ValueError, match="query vector dimensions"):
        Repository("postgresql://example").search(
            [0.0] * 10, 5, MODEL_ID, MODEL_REVISION, 1024, "request-1"
        )


def test_search_is_scoped_to_the_generation_condition_columns(monkeypatch) -> None:
    """Vectors left over from the previous provider stay unreachable.

    schema.sql widens model_revision instead of deleting the old rows, so rows
    written under the previous generation condition survive the migration. They
    can never reach a result because every search is filtered on both identity
    columns, and the chunk primary key keeps the two revisions apart.
    """
    connection = FakeConnection()
    monkeypatch.setattr(repository_module.psycopg, "connect", lambda _dsn: connection)
    monkeypatch.setattr(repository_module, "register_vector", lambda _connection: None)
    monkeypatch.setattr(repository_module, "trace_event", lambda *_args, **_kwargs: None)
    Repository("postgresql://example").search(
        [0.0] * 1024, 5, MODEL_ID, MODEL_REVISION, 1024, "request-1"
    )
    statement = " ".join(connection.fake_cursor.statement.split())
    assert "WHERE c.model_id = %s AND c.model_revision = %s" in statement
