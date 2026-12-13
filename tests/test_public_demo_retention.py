from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from app.services import public_demo_chat


class _Result:
    def __init__(self, rowcount):
        self.rowcount = rowcount


class _Database:
    def __init__(self):
        self.statements = []

    def begin(self):
        return _Transaction()

    def execute(self, statement, parameters):
        self.statements.append((str(statement), parameters))
        return _Result(3 if "public_demo_sessions" in str(statement) else 5)


class _Transaction:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


def test_cleanup_removes_expired_sessions_and_old_rate_buckets(monkeypatch):
    database = _Database()

    @contextmanager
    def fake_session_factory():
        yield database

    monkeypatch.setattr(public_demo_chat, "session_factory", fake_session_factory)
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)

    result = public_demo_chat.cleanup_expired_data(now)

    assert result == {"sessions_deleted": 3, "rate_limit_buckets_deleted": 5}
    assert len(database.statements) == 2
    assert "DELETE FROM public_demo_sessions WHERE expires_at <= :cutoff" in database.statements[0][0]
    assert database.statements[0][1] == {"cutoff": now}
    assert "DELETE FROM public_demo_rate_limits WHERE window_started_at < :cutoff" in database.statements[1][0]
    assert database.statements[1][1] == {"cutoff": now - timedelta(hours=2)}
