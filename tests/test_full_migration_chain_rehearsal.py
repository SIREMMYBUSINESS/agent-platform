from pathlib import Path

from scripts.benchmark_full_migration_chain import (
    START, TARGETS, _assert_producer_rows, _dsn, _percentile_ms,
    _phase_metrics_from_events, _wal_lsn_to_int,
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


def _complete_phase_events():
    phases = (
        "metadata", "constraint_validate", "backfill_insert",
        "backfill_update", "index_messages", "index_attempts",
    )
    events = []
    for index, phase in enumerate(phases):
        common = {"phase": phase, "backend_pid": 1234, "attempt": "measured_retry"}
        events.append({
            **common, "event": "start", "timestamp": float(index * 2),
            "wal_bytes": index * 100, "wal_lsn": f"0/{index * 100:X}",
            "application_name": f"0043:{phase}",
        })
        events.append({
            **common, "event": "end", "timestamp": float(index * 2 + 1),
            "wal_bytes": index * 100 + 50, "wal_lsn": f"0/{index * 100 + 50:X}",
            "application_name": f"0043:{phase}",
        })
    return events


def test_phase_metrics_use_exact_database_boundary_events():
    metrics = _phase_metrics_from_events(
        _complete_phase_events(),
        {
            "metadata": "restart_probe",
            "constraint_validate": "restart_probe",
            "backfill_insert": "measured_retry",
            "backfill_update": "measured_retry",
            "index_messages": "measured_retry",
            "index_attempts": "measured_retry",
        },
    )
    assert set(metrics) == {
        "metadata", "constraint_validate", "backfill_insert",
        "backfill_update", "index_messages", "index_attempts",
    }
    assert metrics["constraint_validate"]["duration_seconds"] == 1.0
    assert metrics["constraint_validate"]["global_wal_lsn_delta_bytes"] == 50
    assert metrics["constraint_validate"]["source_attempt"] == "restart_probe"
    assert metrics["backfill_update"]["source_attempt"] == "measured_retry"


def _restart_probe_events():
    events = []
    for index, phase in enumerate(("metadata", "constraint_validate")):
        for offset, kind in enumerate(("start", "end")):
            events.append({
                "phase": phase,
                "event": kind,
                "attempt": "restart_probe",
                "timestamp": float(index * 2 + offset),
                "wal_bytes": index * 100 + offset * 50,
                "wal_lsn": f"0/{index * 100 + offset * 50:X}",
                "backend_pid": 4321,
                "application_name": f"0043:{phase}",
            })
    events.append({
        "phase": "backfill_insert",
        "event": "start",
        "attempt": "restart_probe",
        "timestamp": 4.0,
        "wal_bytes": 200,
        "wal_lsn": "0/C8",
        "backend_pid": 4321,
        "application_name": "0043:backfill_insert",
    })
    return events


def _phase_attempt_selection():
    return {
        "metadata": "restart_probe",
        "constraint_validate": "restart_probe",
        "backfill_insert": "measured_retry",
        "backfill_update": "measured_retry",
        "index_messages": "measured_retry",
        "index_attempts": "measured_retry",
    }


def test_actual_metadata_and_validation_are_measured_before_retry():
    metrics = _phase_metrics_from_events(
        _restart_probe_events() + _complete_phase_events(),
        _phase_attempt_selection(),
    )
    assert metrics["metadata"]["source_attempt"] == "restart_probe"
    assert metrics["constraint_validate"]["source_attempt"] == "restart_probe"
    assert metrics["backfill_insert"]["source_attempt"] == "measured_retry"


def test_phase_metrics_fail_if_first_attempt_validation_was_not_observed():
    events = [
        event for event in _restart_probe_events()
        if event["phase"] != "constraint_validate"
    ] + _complete_phase_events()
    try:
        _phase_metrics_from_events(events, _phase_attempt_selection())
    except AssertionError as exc:
        assert "restart-probe phase events incomplete" in str(exc)
    else:
        raise AssertionError("retry no-op validation was accepted as the real measurement")


def test_phase_metrics_fail_when_any_phase_boundary_is_missing():
    events = _complete_phase_events()
    events = [event for event in events if not (
        event["phase"] == "constraint_validate" and event["event"] == "end"
    )]
    try:
        _phase_metrics_from_events(
            events,
            {
                "metadata": "restart_probe",
                "constraint_validate": "restart_probe",
                "backfill_insert": "measured_retry",
                "backfill_update": "measured_retry",
                "index_messages": "measured_retry",
                "index_attempts": "measured_retry",
            },
        )
    except AssertionError as exc:
        assert "measurement incomplete" in str(exc)
    else:
        raise AssertionError("incomplete phase measurement was accepted")


def test_phase_metrics_fail_when_a_phase_never_executes():
    events = [
        event for event in _complete_phase_events()
        if event["phase"] != "constraint_validate"
    ]
    try:
        _phase_metrics_from_events(events)
    except AssertionError as exc:
        assert "phase-set mismatch" in str(exc)
    else:
        raise AssertionError("missing phase was accepted")


def test_phase_metrics_reject_duplicate_boundaries():
    events = _complete_phase_events()
    events.append(dict(events[0]))
    try:
        _phase_metrics_from_events(events)
    except AssertionError as exc:
        assert "duplicate" in str(exc)
    else:
        raise AssertionError("duplicate phase boundary was accepted")


def test_postgres_lsn_conversion_is_byte_accurate():
    assert _wal_lsn_to_int("0/10") == 16
    assert _wal_lsn_to_int("1/0") == 2**32


def test_0043_phase_telemetry_and_lock_assertions_are_explicit():
    migration = Path("migrations/versions/0043_outreach_provider_outcomes.py").read_text()
    assert "AGENT_PLATFORM_0043_REHEARSAL_TELEMETRY" in migration
    assert "pg_notify(" in migration
    assert "pg_current_wal_insert_lsn()" in migration
    assert "AGENT_PLATFORM_0043_REHEARSAL_PRODUCER_BARRIER" in migration
    assert "SET LOCAL application_name = '0043:backfill_snapshot_hold'" in migration
    assert "SELECT pg_sleep(0.1)" in migration
    assert 'VALIDATE CONSTRAINT ck_outreach_messages_status' in migration
    assert '_assert_no_access_exclusive_lock("constraint_validate")' in migration
    assert '_assert_no_access_exclusive_lock("backfill_insert")' in migration
    assert '_assert_no_access_exclusive_lock("backfill_update")' in migration
    lock_check = migration.split("def _assert_no_access_exclusive_lock", 1)[1].split("def _upgrade_offline", 1)[0]
    assert "relation = 'outreach_messages'::regclass" in lock_check
    assert "pid = pg_backend_pid()" not in lock_check
