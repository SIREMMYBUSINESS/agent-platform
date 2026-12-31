"""Failure-safety contracts for the production migration chain.

These fast tests complement the disposable-PostgreSQL rehearsal. They do not
claim to replace crash-injection integration tests; they pin the migration
boundaries and fail-closed invariants that those rehearsals must exercise.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations" / "versions"


def _source(revision: str) -> str:
    matches = list(MIGRATIONS.glob(f"{revision}_*.py"))
    assert len(matches) == 1, f"expected exactly one migration for {revision}"
    return matches[0].read_text()


def _upgrade_body(source: str) -> str:
    tree = ast.parse(source)
    upgrade = next(
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "upgrade"
    )
    return ast.get_source_segment(source, upgrade) or ""


def test_0043_keeps_ambiguous_sends_fail_closed_and_ledgered():
    source = _source("0043")
    upgrade = _upgrade_body(source)

    assert "ADD COLUMN IF NOT EXISTS provider_call_started_at" in upgrade
    assert "CREATE TABLE IF NOT EXISTS outreach_delivery_attempts" in upgrade
    assert "BEGIN ISOLATION LEVEL REPEATABLE READ" in upgrade
    assert "ON CONFLICT (message_id, attempt_number) DO NOTHING" in upgrade
    assert "SET status = 'outcome_unknown'" in upgrade
    assert "WHERE status = 'sending'" in upgrade

    # The ledger insert and message transition must remain in the same explicit
    # transaction, so a crash cannot commit only one side of the invariant.
    transaction_start = upgrade.index("BEGIN ISOLATION LEVEL REPEATABLE READ")
    ledger_insert = upgrade.index("INSERT INTO outreach_delivery_attempts", transaction_start)
    message_update = upgrade.index("UPDATE outreach_messages", ledger_insert)
    transaction_commit = upgrade.index('op.execute(sa.text("COMMIT"))', message_update)
    assert transaction_start < ledger_insert < message_update < transaction_commit


def test_0043_interrupted_concurrent_indexes_are_rebuilt_not_trusted():
    upgrade = _upgrade_body(_source("0043"))
    assert "AND NOT indisvalid" in upgrade
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_outreach_messages_status" in upgrade
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_outreach_messages_status" in upgrade
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_outreach_delivery_attempts_scope_created" in upgrade
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_outreach_delivery_attempts_scope_created" in upgrade


def test_0044_assigns_leases_to_sending_rows_without_resending_them():
    upgrade = _upgrade_body(_source("0044"))
    assert "delivery_lease_expires_at" in upgrade
    assert "UPDATE outreach_messages" in upgrade
    assert "WHERE status = 'sending'" in upgrade
    assert "updated_at + INTERVAL '60 seconds'" in upgrade
    # Migration must classify state, not call an outbound provider.
    assert not any(token in upgrade.lower() for token in ("twilio", "httpx.post", "requests.post"))


def test_0037_preflights_existing_overlap_before_installing_exclusion():
    upgrade = _upgrade_body(_source("0037"))
    preflight = upgrade.index("Cannot enable booking overlap protection")
    exclusion = upgrade.index("ADD CONSTRAINT ex_appointment_slots_no_staff_overlap")
    assert "WHERE a.status IN ('reserved', 'booked')" in upgrade
    assert "&&" in upgrade
    assert preflight < exclusion
    assert "EXCLUDE USING gist" in upgrade


def test_0046_uses_concurrent_index_removal_and_preserves_unique_constraints():
    upgrade = _upgrade_body(_source("0046"))
    assert "autocommit_block()" in upgrade
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_businesses_tenant_id" in upgrade
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_contact_channel_consents_lookup" in upgrade
    assert "DROP CONSTRAINT" not in upgrade


def test_full_chain_is_applied_one_revision_at_a_time_and_stops_on_error():
    source = (ROOT / "scripts" / "benchmark_full_migration_chain.py").read_text()
    tree = ast.parse(source)
    run = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run")
    calls = [
        node for node in ast.walk(run)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "command"
        and node.func.attr == "upgrade"
    ]
    # One initial bootstrap to 0029, then one explicit command per target
    # revision inside the ordered loop. No catch-and-continue is permitted.
    assert len(calls) == 2
    loop = next(
        node for node in ast.walk(run)
        if isinstance(node, ast.For)
        and isinstance(node.iter, ast.Name)
        and node.iter.id == "TARGETS"
    )
    loop_source = ast.get_source_segment(source, loop) or ""
    assert "command.upgrade" in loop_source
    assert "except" not in loop_source
    assert "revisions.append(_measure_revision" in loop_source


@pytest.mark.parametrize(
    ("revision", "parent"),
    [
        ("0037", "0036_nullable_event_log_conversation"),
        ("0043", "0042_tenant_default_business"),
        ("0044", "0043_outreach_provider_outcomes"),
        ("0046", "0045_public_demo_chat"),
    ],
)
def test_targeted_failure_revisions_keep_expected_parent(revision: str, parent: str):
    source = _source(revision)
    tree = ast.parse(source)
    assignments = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in {"revision", "down_revision"}
    }
    assert assignments["revision"].startswith(revision)
    assert assignments["down_revision"] == parent
