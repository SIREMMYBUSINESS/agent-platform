from __future__ import annotations

import pytest

from app.workers.outreach_schema import validate_outreach_recovery_schema


class FakeInspector:
    def __init__(self, *, missing_table=None, missing_columns=None, valid=True):
        self.missing_table = missing_table
        self.missing_columns = missing_columns or {}
        self.valid = valid

    def get_table_names(self):
        names = {"outreach_messages", "outreach_delivery_attempts"}
        if self.missing_table:
            names.remove(self.missing_table)
        return sorted(names)

    def get_columns(self, table):
        required = {
            "outreach_messages": {
                "id", "status", "attempts", "provider_call_started_at",
                "delivery_lease_expires_at", "provider_status", "provider_message_id",
                "updated_at",
            },
            "outreach_delivery_attempts": {
                "id", "tenant_id", "business_id", "message_id", "attempt_number",
                "call_started_at", "finished_at", "outcome", "provider_message_id",
                "http_status", "error_code", "retry_after_seconds", "created_at",
            },
        }[table]
        return [{"name": name} for name in sorted(required - self.missing_columns.get(table, set()))]

    def get_check_constraints(self, table):
        if not self.valid:
            return []
        return [{
            "name": "ck_outreach_messages_status",
            "sqltext": "status IN ('scheduled', 'sending', 'sent', 'delivered', 'failed', 'outcome_unknown', 'dry_run')",
        }]

    def get_unique_constraints(self, table):
        if not self.valid:
            return []
        return [{
            "name": "uq_outreach_delivery_attempts_number",
            "column_names": ["message_id", "attempt_number"],
        }]


@pytest.fixture
def inspector_factory(monkeypatch):
    def install(inspector):
        monkeypatch.setattr(
            "app.workers.outreach_schema.inspect",
            lambda _bind: inspector,
        )
    return install


@pytest.mark.parametrize("column", ["provider_call_started_at", "delivery_lease_expires_at"])
def test_recovery_schema_rejects_each_missing_message_column(inspector_factory, column):
    inspector_factory(FakeInspector(missing_columns={"outreach_messages": {column}}))
    with pytest.raises(RuntimeError, match=column):
        validate_outreach_recovery_schema(object())


def test_recovery_schema_rejects_missing_attempt_ledger_table(inspector_factory):
    inspector_factory(FakeInspector(missing_table="outreach_delivery_attempts"))
    with pytest.raises(RuntimeError, match="missing table outreach_delivery_attempts"):
        validate_outreach_recovery_schema(object())


def test_recovery_schema_rejects_missing_attempt_ledger_columns(inspector_factory):
    inspector_factory(FakeInspector(
        missing_columns={"outreach_delivery_attempts": {"call_started_at"}},
    ))
    with pytest.raises(RuntimeError, match="call_started_at"):
        validate_outreach_recovery_schema(object())


def test_recovery_schema_rejects_missing_at_most_once_constraints(inspector_factory):
    inspector_factory(FakeInspector(valid=False))
    with pytest.raises(RuntimeError, match="outcome_unknown status constraint"):
        validate_outreach_recovery_schema(object())


def test_recovery_schema_accepts_complete_migrated_contract(inspector_factory):
    inspector_factory(FakeInspector())
    assert validate_outreach_recovery_schema(object()) is None


def test_worker_schema_gate_runs_before_heartbeat(monkeypatch):
    import app.workers.scheduler as scheduler_module

    events = []
    worker = scheduler_module.SingleProcessWorker.__new__(scheduler_module.SingleProcessWorker)
    worker._region_id = "us-east-1"
    worker._heartbeat = lambda **_kwargs: events.append("heartbeat")
    monkeypatch.setattr(
        scheduler_module,
        "validate_outreach_recovery_schema",
        lambda _bind: (_ for _ in ()).throw(RuntimeError("schema incompatible")),
    )
    monkeypatch.setattr(
        scheduler_module.session_factory,
        "engine",
        property(lambda _self: object()),
        raising=False,
    )
    monkeypatch.setattr(
        scheduler_module,
        "_open_schema_connection",
        lambda: object(),
        raising=False,
    )
    with pytest.raises(RuntimeError, match="schema incompatible"):
        worker.run()
    assert events == []
