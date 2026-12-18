from datetime import UTC, datetime, timedelta

import pytest

from scripts.verify_outreach_quiescence import verify_quiescence


NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class FakeConnection:
    def __init__(self, *, status="stopped", sending=0, total=7,
                 created_at=None, heartbeat_at=None, database="railway",
                 advance_heartbeat=False, add_row_at=None, other_running=0):
        self.status = status
        self.sending = sending
        self.total = total
        self.created_at = created_at or NOW - timedelta(minutes=3)
        self.heartbeat_at = heartbeat_at or NOW - timedelta(seconds=8)
        self.database = database
        self.advance_heartbeat = advance_heartbeat
        self.add_row_at = add_row_at
        self.other_running = other_running
        self.sample = 0
        self.statements = []

    def execute(self, sql, params=None):
        normalized = " ".join(sql.split())
        self.statements.append(normalized)
        if normalized == "SET TRANSACTION READ ONLY":
            return self
        if "current_database()" in normalized:
            self.sample += 1
            return _Result((self.database, "readonly_operator"))
        if "FROM outreach_messages" in normalized:
            if self.add_row_at is not None and self.sample >= self.add_row_at:
                return _Result((self.total + 1, self.sending, self.created_at + timedelta(seconds=5)))
            return _Result((self.total, self.sending, self.created_at))
        if "FROM worker_heartbeats" in normalized:
            heartbeat_at = self.heartbeat_at
            if self.advance_heartbeat and self.sample > 1:
                heartbeat_at += timedelta(seconds=self.sample)
            fresh_running = self.other_running + (1 if self.status == "running" else 0)
            return _Result((self.status, heartbeat_at, fresh_running))
        raise AssertionError(f"Unexpected SQL: {normalized}")

    def commit(self):
        return None


class _Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


def run(connection):
    return verify_quiescence(
        connection,
        worker_id="production-worker-service-id",
        expected_database="railway",
        observation_seconds=10,
        sample_interval_seconds=5,
        now_provider=lambda: NOW,
        sleep=lambda _seconds: None,
    )


def test_passes_only_after_three_stable_read_only_snapshots():
    connection = FakeConnection()
    report = run(connection)
    assert report["result"] == "OUTREACH_QUIESCENCE=PASS"
    assert report["read_only"] is True
    assert len(report["samples"]) == 3
    assert connection.statements.count("SET TRANSACTION READ ONLY") == 3


@pytest.mark.parametrize("status", ["running", "paused", "unknown"])
def test_fails_closed_unless_worker_gracefully_stopped(status):
    with pytest.raises(RuntimeError, match="not 'stopped'"):
        run(FakeConnection(status=status))


def test_fails_when_another_worker_id_has_a_fresh_running_heartbeat():
    with pytest.raises(RuntimeError, match="fresh running worker heartbeat"):
        run(FakeConnection(other_running=1))


def test_fails_when_sending_rows_remain():
    with pytest.raises(RuntimeError, match="status='sending'"):
        run(FakeConnection(sending=1))


def test_fails_when_outreach_rows_are_added_during_observation():
    with pytest.raises(RuntimeError, match="row count changed"):
        run(FakeConnection(add_row_at=2))


def test_fails_when_heartbeat_advances_during_observation():
    with pytest.raises(RuntimeError, match="heartbeat advanced"):
        run(FakeConnection(advance_heartbeat=True))


def test_fails_for_wrong_database():
    with pytest.raises(RuntimeError, match="unexpected database"):
        run(FakeConnection(database="postgres"))


def test_fails_for_stale_heartbeat():
    with pytest.raises(RuntimeError, match="older than"):
        run(FakeConnection(heartbeat_at=NOW - timedelta(hours=1)))
