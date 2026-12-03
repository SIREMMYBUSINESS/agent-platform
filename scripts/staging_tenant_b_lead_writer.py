"""Add lead_writer to the fixed synthetic Tenant B control-plane grant only."""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import UTC, datetime
from urllib.parse import urlsplit

from sqlmodel import select

TENANT_ID = "tenant-isolation-qa-b-20261128"
ROLE = "lead_writer"
ACTOR_ID = "ops-emmy"
CHANGE_REFERENCE = "staging-tenant-b-lead-writer-20261203"
APPROVAL = "ADD lead_writer tenant-isolation-qa-b-20261128"


def _utc_aware(value: datetime) -> datetime:
    """Normalize database timestamps; SQLite may drop timezone info on round-trip."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def add_tenant_b_lead_writer(*, control_session_factory) -> dict[str, int]:
    """Atomically append role to eligible control grants and audit each changed principal."""
    from app.persistence.models import (
        ControlPlaneApiKey, ControlPlaneApiKeyGrant, ControlPlaneGrantChangeAudit,
        TenantDatabaseAssignment,
    )

    changed = 0
    unchanged = 0
    with control_session_factory() as session:
        with session.begin():
            assignment = session.exec(
                select(TenantDatabaseAssignment)
                .where(TenantDatabaseAssignment.tenant_id == TENANT_ID)
                .with_for_update()
            ).first()
            if assignment is None or assignment.status != "active" or assignment.home_region_id != "eu-west-1":
                raise RuntimeError("Tenant B must have its active eu-west-1 control-directory assignment.")

            grants = session.exec(
                select(ControlPlaneApiKeyGrant)
                .where(ControlPlaneApiKeyGrant.tenant_id == TENANT_ID)
                .order_by(ControlPlaneApiKeyGrant.principal_id)
                .with_for_update()
            ).all()
            if not grants:
                raise RuntimeError("No Tenant B control-plane grants exist; credential copy must run first.")

            now = datetime.now(UTC)
            for grant in grants:
                if not grant.enabled:
                    unchanged += 1
                    continue
                key = session.exec(
                    select(ControlPlaneApiKey)
                    .where(
                        ControlPlaneApiKey.id == grant.principal_id,
                        ControlPlaneApiKey.tenant_id == TENANT_ID,
                    )
                    .with_for_update()
                ).first()
                if key is None or key.revoked or (key.expires_at is not None and _utc_aware(key.expires_at) <= now):
                    unchanged += 1
                    continue
                if grant.expires_at is not None and _utc_aware(grant.expires_at) <= now:
                    unchanged += 1
                    continue
                previous = list(grant.roles or [])
                if ROLE in previous:
                    unchanged += 1
                    continue
                resulting = [*previous, ROLE]
                grant.roles = resulting
                session.add(ControlPlaneGrantChangeAudit(
                    tenant_id=TENANT_ID,
                    principal_id=grant.principal_id,
                    actor_id=ACTOR_ID,
                    action="role_added",
                    role=ROLE,
                    previous_roles=previous,
                    resulting_roles=resulting,
                    change_reference=CHANGE_REFERENCE,
                ))
                changed += 1

    return {"grants_changed": changed, "grants_unchanged": unchanged}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", required=True)
    args = parser.parse_args(argv)

    if args.approval != APPROVAL:
        parser.error("The exact Tenant B role-change approval phrase is required.")
    if os.environ.get("GITHUB_ACTIONS", "").lower() != "true":
        parser.error("This operation is restricted to the protected GitHub Actions workflow.")
    if os.environ.get("GITHUB_ENVIRONMENT") != "staging" or os.environ.get("ENVIRONMENT", "").lower() != "staging":
        parser.error("The protected staging environment is required.")
    if os.environ.get("CONTROL_PLANE_GRANT_UPDATE_ENABLED", "").lower() != "true":
        parser.error("CONTROL_PLANE_GRANT_UPDATE_ENABLED=true is required.")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        # Workflow authorization is represented by environment approval + exact dispatch phrase.
        # This command intentionally checks the dedicated one-use workflow authorization marker.
        if os.environ.get("STAGING_GRANT_CHANGE_APPROVED") != "true":
            parser.error("The protected workflow approval marker is missing.")

    from app.config import settings
    from app.persistence.session import control_session_factory

    if settings.environment.lower() != "staging" or not settings.control_database_url:
        parser.error("A separate staging control database is required.")
    regional = urlsplit(settings.database_url)
    control = urlsplit(settings.control_database_url)
    if (
        (regional.hostname or "").lower() != (control.hostname or "").lower()
        or (regional.hostname or "").lower().endswith(".neon.tech") is False
        or regional.path.strip("/") != "neondb"
        or control.path.strip("/") != "agent_platform_control_staging"
    ):
        parser.error("Database pair does not match the approved staging Neon databases.")

    result = add_tenant_b_lead_writer(control_session_factory=control_session_factory)
    print(
        "Tenant B control-plane grant operation complete. "
        f"Changed: {result['grants_changed']}; already present or ineligible: {result['grants_unchanged']}."
    )
    print("Regional grants were not accessed or modified. Audit rows were appended for each change.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
