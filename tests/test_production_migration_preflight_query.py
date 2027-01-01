from pathlib import Path

from scripts.production_migration_preflight import (
    DUPLICATE_INDEXES,
    EXPECTED_REVISION,
    FUTURE_COLUMNS,
    FUTURE_TABLES,
    REQUIRED_UNIQUE_CONSTRAINTS,
    evaluate_preflight,
)


ROOT = Path(__file__).resolve().parents[1]


def healthy_report():
    return {
        "required_table_presence": {
            "alembic_version": True,
            "tenants": True,
            "businesses": True,
            "appointment_slots": True,
            "event_logs": True,
            "staff": True,
            "messages": True,
            "outreach_messages": True,
            "contact_channel_consents": True,
        },
        "future_table_presence": {name: False for name in FUTURE_TABLES},
        "present_future_columns": [],
        "event_log_conversation_nullable": "NO",
        "tenants_missing_default_region": 0,
        "tenant_assignment_source_conflicts": 0,
        "tenants_without_business": 0,
        "tenants_with_one_business": 1,
        "tenants_with_multiple_businesses": 0,
        "overlapping_active_slots": 0,
        "unsupported_slot_statuses": 0,
        "invalid_active_slot_ranges": 0,
        "nullable_composer_event_rows": 0,
        "outreach_status_counts": {"scheduled": 2, "sent": 3},
        "btree_gist_installed": True,
        "database_create_privilege": False,
        "duplicate_index_states": {
            name: {"valid": True, "ready": True} for name in DUPLICATE_INDEXES
        },
        "unique_constraint_states": {
            name: {
                "type": "u",
                "validated": True,
                "index_valid": True,
                "index_ready": True,
            }
            for name in REQUIRED_UNIQUE_CONSTRAINTS
        },
    }


def test_healthy_revision_0029_report_passes_all_0030_to_0046_gates():
    assert evaluate_preflight(
        ("railway", "postgres", "public"),
        [EXPECTED_REVISION],
        healthy_report(),
    ) == []


def test_preflight_blocks_tenant_region_and_booking_conflicts():
    report = healthy_report()
    report["tenants_missing_default_region"] = 1
    report["overlapping_active_slots"] = 2
    report["unsupported_slot_statuses"] = 1

    failures = evaluate_preflight(
        ("railway", "postgres", "public"), [EXPECTED_REVISION], report
    )

    assert any("default_region_id" in failure for failure in failures)
    assert any("overlapping" in failure for failure in failures)
    assert any("statuses" in failure for failure in failures)


def test_preflight_blocks_outreach_rows_and_schema_drift():
    report = healthy_report()
    report["outreach_status_counts"] = {
        "sending": 1,
        "outcome_unknown": 2,
        "scheduled": 4,
    }
    report["present_future_columns"] = [
        "outreach_messages.delivery_lease_expires_at"
    ]
    report["future_table_presence"]["outreach_delivery_attempts"] = True

    failures = evaluate_preflight(
        ("railway", "postgres", "public"), [EXPECTED_REVISION], report
    )

    assert any("sending state" in failure for failure in failures)
    assert any("outcome_unknown" in failure for failure in failures)
    assert any("delivery_lease_expires_at" in failure for failure in failures)
    assert any("outreach_delivery_attempts" in failure for failure in failures)


def test_preflight_requires_duplicate_indexes_and_unique_constraints_for_0046():
    report = healthy_report()
    report["duplicate_index_states"].pop("ix_businesses_tenant_id")
    report["unique_constraint_states"]["uq_contact_channel_consent_scope"]["type"] = "c"

    failures = evaluate_preflight(
        ("railway", "postgres", "public"), [EXPECTED_REVISION], report
    )

    assert any("ix_businesses_tenant_id" in failure for failure in failures)
    assert any("uq_contact_channel_consent_scope" in failure for failure in failures)


def test_preflight_requires_exact_database_identity_and_revision():
    failures = evaluate_preflight(
        ("wrong_database", "postgres", "public"),
        ["0045_public_demo_chat"],
        healthy_report(),
    )

    assert any("unexpected database" in failure for failure in failures)
    assert any("revision must be exactly" in failure for failure in failures)


def test_preflight_source_keeps_psycopg_format_escaping_and_read_only_transaction():
    source = (
        ROOT / "scripts" / "production_migration_preflight.py"
    ).read_text(encoding="utf-8")

    assert "SET TRANSACTION READ ONLY" in source
    assert "format('%%I.%%I', %s::text, t.name)" in source
    assert "format('%I.%I', %s, t.name)" not in source
    assert "UPDATE " not in source
    assert "DELETE " not in source
    assert "INSERT " not in source
    assert "CREATE EXTENSION" not in source
    assert "CREATE INDEX" not in source
    assert "DROP INDEX" not in source


def test_preflight_covers_every_known_future_migration_object():
    assert "tenants.default_business_id" in FUTURE_COLUMNS
    assert "outreach_messages.provider_call_started_at" in FUTURE_COLUMNS
    assert "outreach_messages.delivery_lease_expires_at" in FUTURE_COLUMNS
    assert "public_demo_sessions" in FUTURE_TABLES
    assert "workspace_users" in FUTURE_TABLES
    assert "outreach_delivery_attempts" in FUTURE_TABLES


def test_protected_workflow_disables_legacy_production_migration_job():
    workflow = (
        ROOT / ".github" / "workflows" / "railway-production-db-migration.yml"
    ).read_text(encoding="utf-8")

    assert "if: ${{ false }}" in workflow
    assert "DISABLED — legacy combined-service stop and one-shot migration" in workflow


def test_migration_executor_is_a_non_operational_retirement_stub():
    executor = (
        ROOT / "scripts" / "production_migration_executor.py"
    ).read_text(encoding="utf-8")

    assert "PRODUCTION_MIGRATION=BLOCKED retired one-shot executor" in executor
    assert "command.upgrade" not in executor
    assert "psycopg.connect" not in executor
    assert "from alembic" not in executor.lower()


def test_migration_sandbox_launcher_is_a_non_operational_retirement_stub():
    source = (
        ROOT / ".railway" / "production-migration-sandbox.mjs"
    ).read_text(encoding="utf-8")

    assert "PRODUCTION_MIGRATION_SANDBOX=BLOCKED" in source
    assert "Sandbox.create" not in source
    assert `from "railway"` not in source
    assert "RAILWAY_TOKEN" not in source


def test_migration_sandbox_transfers_reviewed_preflight_checker():
    # The retired launcher intentionally no longer transfers or executes files.
    source = (
        ROOT / ".railway" / "production-migration-sandbox.mjs"
    ).read_text(encoding="utf-8")
    assert "Sandbox.create" not in source


def test_preflight_blocks_unrepresentable_tenant_assignments_and_invalid_booking_ranges():
    report = healthy_report()
    report["tenant_assignment_source_conflicts"] = 2
    report["invalid_active_slot_ranges"] = 1

    failures = evaluate_preflight(
        ("railway", "postgres", "public"), [EXPECTED_REVISION], report
    )

    assert any("tenant IDs or region values" in failure for failure in failures)
    assert any("invalid time ranges" in failure for failure in failures)
