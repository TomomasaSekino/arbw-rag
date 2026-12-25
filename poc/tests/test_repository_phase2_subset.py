from datetime import datetime, timezone

import arbw_poc.repository as repository_module
from arbw_poc.repository import Repository


MODEL_ID = "qwen3-embedding:0.6b"
MODEL_REVISION = "9" * 64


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
        return [(1019, "https://example.invalid/", "title", datetime(2026, 1, 1, tzinfo=timezone.utc), 1)]


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.fake_cursor


def test_search_subset_filters_to_the_fixed_article_set(monkeypatch) -> None:
    connection = FakeConnection()
    monkeypatch.setattr(repository_module.psycopg, "connect", lambda _dsn: connection)
    monkeypatch.setattr(repository_module, "register_vector", lambda _connection: None)
    monkeypatch.setattr(repository_module, "trace_event", lambda *_args, **_kwargs: None)

    hits = Repository("postgresql://example").search_subset(
        [0.0] * 1024,
        5,
        MODEL_ID,
        MODEL_REVISION,
        1024,
        (358, 1019, 1039, 1338, 1721, 1766),
        "request-1",
    )

    statement = " ".join(connection.fake_cursor.statement.split())
    assert "c.article_id = ANY(%s)" in statement
    assert connection.fake_cursor.parameters[2] == [358, 1019, 1039, 1338, 1721, 1766]
    assert connection.fake_cursor.parameters[4] == 5
    assert hits[0].article_id == 1019
