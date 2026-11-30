"""Provision one tenant home-region assignment in the separate staging control DB.

This administrative command is TTY-gated and requires an explicit environment
opt-in. It creates no tenant/business/customer records and never moves data.
"""

from __future__ import annotations

import argparse
import os
import sys
from urllib.parse import urlsplit

from app.regions.directory_service import TenantDirectoryProvisioningService


def provision_tenant_assignment(
    *,
    tenant_id: str,
    home_region_id: str,
    actor_id: str,
    change_reference: str | None = None,
) -> dict:
    from app.config import settings
    from app.persistence.session import control_session_factory
    from app.persistence.unit_of_work import UnitOfWork

    if settings.environment.strip().lower() != "staging":
        raise ValueError("tenant directory provisioning is restricted to ENVIRONMENT=staging")
    if os.environ.get("TENANT_DIRECTORY_PROVISIONING_ENABLED", "").strip().lower() not in {
        "1", "true", "yes",
    }:
        raise ValueError("set TENANT_DIRECTORY_PROVISIONING_ENABLED=true for this operation")
    if not settings.control_database_url:
        raise ValueError("CONTROL_DATABASE_URL must point to the separate control database")

    control = urlsplit(settings.control_database_url)
    regional = urlsplit(settings.database_url)
    control_identity = (
        (control.hostname or "").lower(),
        control.port or 5432,
        control.path.rstrip("/").lower(),
    )
    regional_identity = (
        (regional.hostname or "").lower(),
        regional.port or 5432,
        regional.path.rstrip("/").lower(),
    )
    if control_identity == regional_identity:
        raise ValueError("control database must be separate from the regional customer database")

    return TenantDirectoryProvisioningService(
        uow_factory=lambda: UnitOfWork(control_session_factory),
    ).provision_assignment(
        tenant_id=tenant_id,
        home_region_id=home_region_id,
        actor_id=actor_id,
        change_reference=change_reference,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision one tenant-to-region assignment in the staging control directory."
    )
    parser.add_argument("--tenant-id", required=True, help="opaque tenant ID")
    parser.add_argument("--home-region-id", required=True, help="approved region catalog ID")
    parser.add_argument("--actor-id", required=True, help="stable operator ID (not an email address)")
    parser.add_argument("--change-reference", help="optional change/ticket ID; no customer details")
    args = parser.parse_args(argv)

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("requires an interactive terminal; do not run from CI or captured deployment logs")

    confirmation = input(
        f"Create the initial directory assignment for tenant {args.tenant_id!r} "
        f"in {args.home_region_id!r}? No customer data will be moved. [y/N] "
    ).strip().lower()
    if confirmation not in {"y", "yes"}:
        print("No assignment created.", file=sys.stderr)
        return 1

    try:
        result = provision_tenant_assignment(
            tenant_id=args.tenant_id,
            home_region_id=args.home_region_id,
            actor_id=args.actor_id,
            change_reference=args.change_reference,
        )
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    if result["created"]:
        print(f"Provisioned tenant {result['tenant_id']} -> {result['home_region_id']} ({result['status']}).")
    else:
        print(f"Assignment already exists unchanged: {result['tenant_id']} -> {result['home_region_id']}.")
    print("Audit: assignment_provisioned (append-only). No customer records were read, copied, or moved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
