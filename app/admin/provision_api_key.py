"""Provision a tenant-scoped dashboard key from an interactive admin terminal.

This command intentionally requires a TTY. Never invoke it from a CI job,
application startup, or a command whose stdout is captured in deployment logs.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import os
import sys
from urllib.parse import urlsplit
from uuid import uuid4

from app.auth.api_keys import generate_api_key, hash_api_key


def _positive_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number of days") from None
    if not 1 <= days <= 3650:
        raise argparse.ArgumentTypeError("must be between 1 and 3650 days")
    return days


def provision_dashboard_key(*, tenant_id: str, expires_in_days: int = 90, staff_availability_admin: bool = False) -> tuple[str, str, datetime]:
    """Atomically persist the dashboard's tenant-scoped read grant."""
    from app.persistence import UnitOfWork, session_factory
    from app.persistence.models import ApiKey, ApiKeyGrant
    from app.config import settings

    if not tenant_id.strip():
        raise ValueError("tenant ID cannot be blank")
    if not 1 <= expires_in_days <= 3650:
        raise ValueError("expiry must be between 1 and 3650 days")
    if os.environ.get("ENVIRONMENT", "").strip().lower() != "staging":
        raise ValueError("staging key provisioning refused: ENVIRONMENT must be staging")
    if os.environ.get("STAGING_CREDENTIAL_PROVISIONING_ENABLED", "").strip().lower() not in {
        "1", "true", "yes",
    }:
        raise ValueError("set STAGING_CREDENTIAL_PROVISIONING_ENABLED=true for this operation")
    database_host = urlsplit(settings.database_url).hostname or ""
    if not database_host.lower().endswith(".neon.tech"):
        raise ValueError("staging key provisioning refused: database host must be Neon")

    raw_key = generate_api_key()
    principal_id = str(uuid4())
    issued_at = datetime.now(UTC)
    expires_at = issued_at + timedelta(days=expires_in_days)

    if settings.control_plane_api_keys_enabled:
        from app.persistence.session import control_session_factory
        from app.persistence.control_auth_uow import ControlPlaneAuthUnitOfWork
        from app.regions.catalog import get_region

        if not settings.control_database_url:
            raise ValueError("control-plane API-key provisioning requires CONTROL_DATABASE_URL")
        control_host = urlsplit(settings.control_database_url).hostname or ""
        if not control_host.lower().endswith(".neon.tech"):
            raise ValueError("control-plane API-key provisioning refused: control DB must be Neon staging")
        regional_parts, control_parts = urlsplit(settings.database_url), urlsplit(settings.control_database_url)
        if ((regional_parts.hostname or "").lower(), regional_parts.port, regional_parts.path) == (
            (control_parts.hostname or "").lower(), control_parts.port, control_parts.path
        ):
            raise ValueError("control and regional databases must be separate")
        with UnitOfWork(session_factory) as regional:
            if regional.tenants.get(tenant_id=tenant_id) is None:
                raise ValueError(f"No existing regional tenant has ID {tenant_id!r}; no key was created.")
        with ControlPlaneAuthUnitOfWork(control_session_factory) as control:
            assignment = control.tenant_database_assignments.get(tenant_id=tenant_id)
            if assignment is None or assignment.status != "active":
                raise ValueError("tenant must have an active control-directory assignment")
            get_region(assignment.home_region_id)
            control.api_keys.create(
                principal_id=principal_id, tenant_id=tenant_id,
                key_hash=hash_api_key(raw_key), issued_at=issued_at, expires_at=expires_at,
            )
            control.api_key_grants.create(
                principal_id=principal_id, tenant_id=tenant_id,
                roles=["lead_reader", "conversation_reader",
                       *(["staff_availability_admin"] if staff_availability_admin else [])],
                enabled=True, expires_at=expires_at,
            )
        return tenant_id, raw_key, expires_at

    with UnitOfWork(session_factory) as uow:
        tenant = uow.tenants.get(tenant_id=tenant_id)
        if tenant is None:
            raise ValueError(f"No existing tenant has ID {tenant_id!r}; no key was created.")
        uow.session.add_all([
            ApiKey(
                id=principal_id,
                tenant_id=tenant.id,
                key_hash=hash_api_key(raw_key),
                revoked=False,
                issued_at=issued_at,
                expires_at=expires_at,
            ),
            ApiKeyGrant(
                principal_id=principal_id,
                tenant_id=tenant.id,
                roles=[
                    "lead_reader", "conversation_reader",
                    *(["staff_availability_admin"] if staff_availability_admin else []),
                ],
                enabled=True,
                expires_at=expires_at,
            ),
        ])

    return tenant.name, raw_key, expires_at


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create one expiring, tenant-scoped dashboard API key with read-only lead and conversation access."
    )
    parser.add_argument("--tenant-id", required=True, help="ID of an existing tenant")
    parser.add_argument(
        "--expires-in-days", type=_positive_days, default=90,
        help="key and grant lifetime in days (default: 90; maximum: 3650)",
    )
    parser.add_argument(
        "--staff-availability-admin", action="store_true",
        help="explicitly grant staff_availability_admin (owner/admin-only availability management)",
    )
    args = parser.parse_args(argv)

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("requires an interactive terminal; do not run from CI or captured deployment logs")

    grant_label = "dashboard read + staff availability admin" if args.staff_availability_admin else "dashboard read-only"
    confirmation = input(
        f"Create a {args.expires_in_days}-day {grant_label} API key for tenant {args.tenant_id!r}? [y/N] "
    ).strip().lower()
    if confirmation not in {"y", "yes"}:
        print("No key created.", file=sys.stderr)
        return 1

    from app.config import settings
    try:
        tenant_name, raw_key, expires_at = provision_dashboard_key(
            tenant_id=args.tenant_id,
            expires_in_days=args.expires_in_days,
            staff_availability_admin=args.staff_availability_admin,
        )
    except ValueError as exc:
        parser.error(str(exc))

    if settings.control_plane_api_keys_enabled:
        print(f"Provisioned control-plane tenant ID: {args.tenant_id}")
    else:
        print(f"Provisioned tenant: {tenant_name} ({args.tenant_id})")
    print("Grants: lead_reader, conversation_reader" + (", staff_availability_admin" if args.staff_availability_admin else ""))
    print(f"Expires (UTC): {expires_at.isoformat()}")
    print("Copy this key now; it will not be shown again:")
    print(raw_key)
    print("Deliver it to the tenant through a secure channel. Do not paste it into chat, logs, or source control.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
