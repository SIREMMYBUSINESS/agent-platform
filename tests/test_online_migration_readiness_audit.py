from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ROOT / "migrations" / "versions"
AUDIT = ROOT / "docs" / "production-online-migration-readiness-audit.md"

EXPECTED = [
    "0030_tenant_database_assignments.py",
    "0031_voice_number_routes.py",
    "0032_workspace_identity_magic_links.py",
    "0033_business_voice_rate_limits.py",
    "0034_workspace_staff_mappings.py",
    "0035_message_sent_by_staff.py",
    "0036_nullable_event_log_conversation.py",
    "0037_booking_slot_overlap_protection.py",
    "0038_staff_availability_and_holidays.py",
    "0039_voice_transcription_consent_and_call_capture.py",
    "0040_voice_call_booking_turns.py",
    "0041_tenant_directory_audit.py",
    "0042_tenant_default_business.py",
    "0043_outreach_provider_outcomes.py",
    "0044_outreach_delivery_leases.py",
    "0045_public_demo_chat.py",
    "0046_redundant_index_cleanup.py",
]


def _literal_assignment(tree: ast.Module, name: str):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"missing literal {name}")


def test_audit_covers_every_migration_in_the_production_gap():
    assert AUDIT.is_file()
    audit = AUDIT.read_text(encoding="utf-8")
    for filename in EXPECTED:
        assert filename in audit, f"audit inventory missing {filename}"


def test_production_migration_chain_is_linear_from_0029_to_0046():
    actual = sorted(
        path.name for path in VERSIONS.glob("*.py")
        if re.match(r"^00(?:3[0-9]|4[0-6])_", path.name)
    )
    assert actual == EXPECTED

    previous = "0029_single_worker_heartbeat"
    for filename in EXPECTED:
        tree = ast.parse((VERSIONS / filename).read_text(encoding="utf-8"))
        assert _literal_assignment(tree, "down_revision") == previous, filename
        revision = _literal_assignment(tree, "revision")
        assert isinstance(revision, str) and revision
        previous = revision
    assert previous == "0046_redundant_index_cleanup"


def test_audit_explicitly_records_online_migration_blockers_and_safety_boundary():
    audit = AUDIT.read_text(encoding="utf-8")
    required_findings = [
        "NOT READY for an online production migration",
        "0037's non-concurrent exclusion-constraint build",
        "0042",
        "0043",
        "0044",
        "outreach_lease_recovery",
        "deploymentRemove",
        "No production action is authorized",
    ]
    for finding in required_findings:
        assert finding in audit
