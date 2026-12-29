from pathlib import Path

from scripts.benchmark_full_migration_chain import (
    START, TARGETS, _assert_producer_rows, _dsn, _percentile_ms,
)


def test_rehearsal_targets_exact_linear_chain():
    assert START == "0029_single_worker_heartbeat"
    assert TARGETS[0] == "0030_tenant_db_route"
    assert TARGETS[-1] == "0046_redundant_index_cleanup"
    assert len(TARGETS) == 17


def test_rehearsal_rejects_non_local_database(monkeypatch):
    monkeypatch.setenv(
        "POSTGRES_TEST_DATABASE_URL",
        "postgresql://user:secret@production.example.com/database",
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    try:
        _dsn()
    except RuntimeError as exc:
        assert "local disposable" in str(exc)
    else:
        raise AssertionError("non-local database endpoint was accepted")


def test_rehearsal_requires_database_url(monkeypatch):
    monkeypatch.delenv("POSTGRES_TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    try:
        _dsn()
    except RuntimeError as exc:
        assert "POSTGRES_TEST_DATABASE_URL" in str(exc)
    else:
        raise AssertionError("missing database URL was accepted")



def test_concurrent_producer_rows_must_be_fully_accounted_for():
    # Rows may be classified by 0043 with one attempt, or remain sending
    # for 0044; neither state may have a mismatched attempt ledger.
    _assert_producer_rows((10, 6, 4, 0, 0, 0), 10)


def test_concurrent_producer_rows_rejects_lost_rows():
    try:
        _assert_producer_rows((9, 6, 3, 0, 0, 0), 10)
    except AssertionError as exc:
        assert "row loss" in str(exc)
    else:
        raise AssertionError("missing producer row was accepted")


def test_concurrent_producer_rows_rejects_missing_attempt_ledger():
    try:
        _assert_producer_rows((10, 7, 3, 1, 0, 0), 10)
    except AssertionError as exc:
        assert "ledger inconsistency" in str(exc)
    else:
        raise AssertionError("classified producer without attempt was accepted")


def test_concurrent_producer_rows_rejects_unexpected_attempt():
    try:
        _assert_producer_rows((10, 6, 4, 0, 1, 0), 10)
    except AssertionError as exc:
        assert "ledger inconsistency" in str(exc)
    else:
        raise AssertionError("sending producer with attempt was accepted")


def test_producer_latency_percentile_is_stable():
    assert _percentile_ms([0.001, 0.002, 0.003, 0.004, 0.005], 0.95) == 4.0



def test_concurrent_sending_producer_rows_require_0044_lease():
    try:
        _assert_producer_rows((10, 1, 9, 0, 0, 1), 10)
    except AssertionError as exc:
        assert "missing 0044 lease" in str(exc)
    else:
        raise AssertionError("sending producer without 0044 lease was accepted")



def test_0043_uses_restartable_metadata_and_repeatable_read_phases():
    migration = Path("migrations/versions/0043_outreach_provider_outcomes.py").read_text()
    assert "ADD COLUMN IF NOT EXISTS provider_call_started_at" in migration
    assert "CREATE TABLE IF NOT EXISTS outreach_delivery_attempts" in migration
    assert "autocommit_block()" in migration
    assert "BEGIN ISOLATION LEVEL REPEATABLE READ" in migration
    assert "ON CONFLICT (message_id, attempt_number) DO NOTHING" in migration
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_outreach_messages_status" in migration
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_outreach_delivery_attempts_scope_created" in migration
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_outreach_messages_status" in migration
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_outreach_delivery_attempts_scope_created" in migration
    assert "AND NOT indisvalid" in migration


def test_builder_identity_rejects_exited_or_recycled_backend():
    from scripts.benchmark_full_migration_chain import _builder_identity_matches

    observed = (4321, "2026-12-29 12:00:00+00")
    same_session = (
        4321, "2026-12-29 12:00:00+00",
        "rehearsal:interrupted_index", "active", "outreach_messages",
    )
    recycled_pid = (
        4321, "2026-12-29 12:00:01+00",
        "other_session", "active", "outreach_messages",
    )
    exited_session = None

    assert _builder_identity_matches(observed, same_session)
    assert not _builder_identity_matches(observed, recycled_pid)
    assert not _builder_identity_matches(observed, exited_session)
