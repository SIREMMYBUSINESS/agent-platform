from pathlib import Path

from scripts.production_migration_chain import EXPECTED_PARENTS
from scripts.production_migration_step_checks import (
    CONSTRAINTS,
    DATA_CHECKS,
    INDEXES,
    REMOVED_INDEXES,
    SUPPORTED_REVISIONS,
    TABLES,
    verify_revision_invariants,
)


ROOT = Path(__file__).resolve().parents[1]


def test_every_one_of_the_17_revisions_has_a_post_migration_contract():
    assert set(SUPPORTED_REVISIONS) == set(EXPECTED_PARENTS)
    assert len(SUPPORTED_REVISIONS) == 17
    assert callable(verify_revision_invariants)


def test_revision_contracts_cover_required_schema_and_special_invariants():
    assert "tenant_database_assignments" in TABLES["0030_tenant_db_route"]
    assert "outreach_delivery_attempts" in TABLES["0043_outreach_provider_outcomes"]
    assert "ex_appointment_slots_no_staff_overlap" in CONSTRAINTS[
        "0037_booking_slot_overlap_protection"
    ]
    assert "trg_tenant_database_assignment_audit_append_only" in str(
        TABLES.get("0041_tenant_directory_audit", ())
    ) or "0041_tenant_directory_audit" in INDEXES
    assert "0042_tenant_default_business" in DATA_CHECKS
    assert "0043_outreach_provider_outcomes" in DATA_CHECKS
    assert REMOVED_INDEXES["0046_redundant_index_cleanup"] == (
        "ix_businesses_tenant_id",
        "ix_contact_channel_consents_lookup",
    )


def test_post_migration_invariant_checker_is_read_only():
    source = (
        ROOT / "scripts" / "production_migration_step_checks.py"
    ).read_text(encoding="utf-8").upper()
    for forbidden in (
        "INSERT INTO",
        "UPDATE ",
        "DELETE FROM",
        "CREATE ",
        "ALTER ",
        "DROP ",
        "TRUNCATE ",
    ):
        assert forbidden not in source
