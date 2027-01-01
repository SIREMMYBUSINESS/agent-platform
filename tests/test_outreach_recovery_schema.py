from __future__ import annotations

import pytest

from app.workers.outreach_schema import validate_outreach_recovery_schema


STATUS_SQL = (
    "status IN ('scheduled', 'sending', 'sent', 'delivered', 'failed', "
    "'outcome_unknown', 'dry_run')"
)
OUTCOME_SQL = (
    "outcome IN ('claimed', 'accepted', 'definite_failure', 'retryable', "
    "'outcome_unknown', 'not_started')"
)


class FakeInspector:
    def __init__(
        self, *, missing_table=None, missing_columns=None, constraints=None,
        unique_constraints=None,
    ):
        self.missing_table = missing_table
        self.missing_columns = missing_columns or {}
        self.constraints = constraints or {
            "outreach_messages": [{
                "name": "ck_outreach_messages_status",
                "sqltext": STATUS_SQL,
                "dialect_options": {"not_valid": False},
            }],
            "outreach_delivery_attempts": [
                {
                    "name": "ck_outreach_delivery_attempts_outcome",
                    "sqltext": OUTCOME_SQL,
                    "dialect_options": {"not_valid": False},
                },
                {
                    "name": "ck_outreach_delivery_attempts_number",
                    "sqltext": "attempt_number >= 1",
                    "dialect_options": {"not_valid": False},
                },
            ],
        }
        self.unique_constraints = ([{
            "name": "uq_outreach_delivery_attempts_number",
            "column_names": ["message_id", "attempt_number"],
        }] if unique_constraints is None else unique_constraints)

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
        return self.constraints.get(table, [])

    def get_unique_constraints(self, table):
        return self.unique_constraints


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


@pytest.mark.parametrize(
    ("table", "constraint_name", "constraint"),
    [
        ("outreach_messages", "ck_outreach_messages_status", None),
        ("outreach_delivery_attempts", "ck_outreach_delivery_attempts_outcome", None),
        ("outreach_delivery_attempts", "ck_outreach_delivery_attempts_number", None),
        ("outreach_messages", "ck_outreach_messages_status", {
            "name": "ck_outreach_messages_status", "sqltext": "status IN ('sending')",
            "dialect_options": {"not_valid": False},
        }),
        ("outreach_messages", "ck_outreach_messages_status", {
            "name": "ck_outreach_messages_status", "sqltext": STATUS_SQL,
            "dialect_options": {"not_valid": True},
        }),
        ("outreach_delivery_attempts", "ck_outreach_delivery_attempts_outcome", {
            "name": "ck_outreach_delivery_attempts_outcome",
            "sqltext": "outcome IN ('claimed', 'accepted')",
            "dialect_options": {"not_valid": False},
        }),
        ("outreach_delivery_attempts", "ck_outreach_delivery_attempts_outcome", {
            "name": "ck_outreach_delivery_attempts_outcome", "sqltext": OUTCOME_SQL,
            "dialect_options": {"not_valid": True},
        }),
        ("outreach_delivery_attempts", "ck_outreach_delivery_attempts_number", {
            "name": "ck_outreach_delivery_attempts_number", "sqltext": "attempt_number >= 0",
            "dialect_options": {"not_valid": False},
        }),
        ("outreach_delivery_attempts", "ck_outreach_delivery_attempts_number", {
            "name": "ck_outreach_delivery_attempts_number", "sqltext": "attempt_number >= 1",
            "dialect_options": {"not_valid": True},
        }),
    ],
)
def test_recovery_schema_rejects_missing_incorrect_or_unvalidated_checks(
    inspector_factory, table, constraint_name, constraint
):
    constraints = {
        "outreach_messages": [{
            "name": "ck_outreach_messages_status",
            "sqltext": STATUS_SQL,
            "dialect_options": {"not_valid": False},
        }],
        "outreach_delivery_attempts": [
            {
                "name": "ck_outreach_delivery_attempts_outcome",
                "sqltext": OUTCOME_SQL,
                "dialect_options": {"not_valid": False},
            },
            {
                "name": "ck_outreach_delivery_attempts_number",
                "sqltext": "attempt_number >= 1",
                "dialect_options": {"not_valid": False},
            },
        ],
    }
    constraints[table] = [item for item in constraints[table] if item["name"] != constraint_name]
    if constraint is not None:
        constraints[table].append(constraint)
    inspector_factory(FakeInspector(constraints=constraints))
    expected = {
        "ck_outreach_messages_status": "outcome_unknown status constraint",
        "ck_outreach_delivery_attempts_outcome": "delivery outcome constraint",
        "ck_outreach_delivery_attempts_number": "positive attempt-number constraint",
    }[constraint_name]
    with pytest.raises(RuntimeError, match=expected):
        validate_outreach_recovery_schema(object())


def test_recovery_schema_rejects_missing_attempt_unique_constraint(inspector_factory):
    inspector_factory(FakeInspector(unique_constraints=[]))
    with pytest.raises(RuntimeError, match="unique \(message_id, attempt_number\)"):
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
        "_validate_outreach_recovery_database",
        lambda: (_ for _ in ()).throw(RuntimeError("schema incompatible")),
    )
    with pytest.raises(RuntimeError, match="schema incompatible"):
        worker.run()
    assert events == []
