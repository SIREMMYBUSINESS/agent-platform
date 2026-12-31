"""Static verifier for the production Alembic revision chain.

This module reads migration source only. It does not import migration modules,
connect to a database, or execute DDL.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterable


EXPECTED_PARENTS = {
    "0030_tenant_db_route": "0029_single_worker_heartbeat",
    "0031_voice_number_routes": "0030_tenant_db_route",
    "0032_workspace_identity_magic_links": "0031_voice_number_routes",
    "0033_business_voice_rate_limits": "0032_workspace_identity_magic_links",
    "0034_workspace_staff_mappings": "0033_business_voice_rate_limits",
    "0035_message_sent_by_staff": "0034_workspace_staff_mappings",
    "0036_nullable_event_log_conversation": "0035_message_sent_by_staff",
    "0037_booking_slot_overlap_protection": "0036_nullable_event_log_conversation",
    "0038_staff_availability_and_holidays": "0037_booking_slot_overlap_protection",
    "0039_voice_transcription_consent_and_call_capture": "0038_staff_availability_and_holidays",
    "0040_voice_call_booking_turns": "0039_voice_transcription_consent_and_call_capture",
    "0041_tenant_directory_audit": "0040_voice_call_booking_turns",
    "0042_tenant_default_business": "0041_tenant_directory_audit",
    "0043_outreach_provider_outcomes": "0042_tenant_default_business",
    "0044_outreach_delivery_leases": "0043_outreach_provider_outcomes",
    "0045_public_demo_chat": "0044_outreach_delivery_leases",
    "0046_redundant_index_cleanup": "0045_public_demo_chat",
}
START_REVISION = "0029_single_worker_heartbeat"
TARGET_REVISION = "0046_redundant_index_cleanup"


def _literal_assignment(tree: ast.Module, name: str):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
                return ast.literal_eval(node.value)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            return ast.literal_eval(node.value)
    raise ValueError(f"migration is missing a literal {name} assignment")


def _migration_files(directory: Path) -> Iterable[Path]:
    return sorted(directory.glob("*.py"))


def verify_migration_chain(migrations_dir: Path | str) -> list[str]:
    """Validate the complete graph and return the ordered 0029..0046 chain.

    Raises ValueError on missing/duplicate revisions, unexpected parents,
    merge points, branches, or a head other than the exact target revision.
    """
    directory = Path(migrations_dir)
    if not directory.is_dir():
        raise ValueError(f"migration directory does not exist: {directory}")

    revisions: dict[str, tuple[str | None, Path]] = {}
    for path in _migration_files(directory):
        if path.name in {"__init__.py", "script.py.mako"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        try:
            revision = _literal_assignment(tree, "revision")
            parent = _literal_assignment(tree, "down_revision")
        except ValueError:
            # Ignore helper modules that are not Alembic revision files.
            continue
        if not isinstance(revision, str) or not revision:
            raise ValueError(f"{path.name}: revision must be a non-empty string")
        if parent is not None and not isinstance(parent, str):
            raise ValueError(f"{path.name}: merge/multiple-parent revision is not allowed")
        if revision in revisions:
            raise ValueError(f"duplicate Alembic revision {revision}")
        revisions[revision] = (parent, path)

    if START_REVISION not in revisions:
        raise ValueError(f"missing required start revision {START_REVISION}")

    ordered = [START_REVISION]
    parent = START_REVISION
    for revision, expected_parent in EXPECTED_PARENTS.items():
        if expected_parent != parent:
            raise ValueError(f"internal expected-chain definition is discontinuous at {revision}")
        actual = revisions.get(revision)
        if actual is None:
            raise ValueError(f"missing required migration revision {revision}")
        if actual[0] != expected_parent:
            raise ValueError(
                f"{revision} must descend from {expected_parent}; observed {actual[0]!r}"
            )
        ordered.append(revision)
        parent = revision

    children: dict[str, list[str]] = {}
    for revision, (down_revision, _) in revisions.items():
        if down_revision is not None:
            children.setdefault(down_revision, []).append(revision)
    heads = sorted(revision for revision in revisions if revision not in children)
    if heads != [TARGET_REVISION]:
        raise ValueError(f"expected exactly one Alembic head {TARGET_REVISION}; observed {heads!r}")

    # Every revision after 0029 must be part of the reviewed path; an additional
    # branch would make a supposedly linear production upgrade ambiguous.
    reachable = set(ordered)
    unexpected = sorted(set(revisions) - reachable - {
        revision for revision in revisions if revision == START_REVISION
        or revision in _ancestors_of(START_REVISION, revisions)
    })
    if unexpected:
        raise ValueError("unexpected migration revisions outside reviewed chain: " + ", ".join(unexpected))

    return ordered


def _ancestors_of(revision: str, revisions: dict[str, tuple[str | None, Path]]) -> set[str]:
    ancestors: set[str] = set()
    current = revision
    while current in revisions:
        parent = revisions[current][0]
        if parent is None or parent in ancestors:
            break
        ancestors.add(parent)
        current = parent
    return ancestors
