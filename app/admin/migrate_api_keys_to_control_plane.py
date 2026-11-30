"""Staging-only, tenant-scoped copy of existing API-key hashes and grants.

This is additive: source regional credential rows are never deleted or changed.
The copy is idempotent and only proceeds for a tenant with an active control-directory
assignment. Cross-database writes are not atomic; reruns reconcile a partial copy.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import os
import sys
from urllib.parse import urlsplit

from sqlmodel import select

from app.persistence.models import ApiKey, ApiKeyGrant, ControlPlaneApiKey, ControlPlaneApiKeyGrant


def _utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def copy_tenant_api_keys(*, tenant_id: str, regional_session_factory, control_uow_factory) -> dict[str, int]:
    """Copy key hashes and grants into the control DB; never delete regional records."""
    tenant_id = tenant_id.strip() if isinstance(tenant_id, str) else ""
    if not tenant_id or any(ch.isspace() for ch in tenant_id) or len(tenant_id) > 160:
        raise ValueError("tenant_id must be a valid nonblank identifier")

    with regional_session_factory() as regional:
        source_keys = list(regional.exec(
            select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.id)
        ).all())
        source_grants = list(regional.exec(
            select(ApiKeyGrant).where(ApiKeyGrant.tenant_id == tenant_id).order_by(ApiKeyGrant.principal_id)
        ).all())
        key_snapshot = [
            {"id": row.id, "tenant_id": row.tenant_id, "key_hash": row.key_hash,
             "revoked": row.revoked, "issued_at": _utc(row.issued_at), "expires_at": _utc(row.expires_at)}
            for row in source_keys
        ]
        grant_snapshot = [
            {"principal_id": row.principal_id, "tenant_id": row.tenant_id,
             "roles": list(row.roles or []), "enabled": row.enabled, "expires_at": _utc(row.expires_at)}
            for row in source_grants
        ]

    with control_uow_factory() as control:
        assignment = control.tenant_database_assignments.get(tenant_id=tenant_id)
        if assignment is None or assignment.status != "active":
            raise ValueError("tenant must have an active control-directory assignment")
        copied_keys = 0
        copied_grants = 0
        for key in key_snapshot:
            existing = control.session.exec(
                select(ControlPlaneApiKey).where(ControlPlaneApiKey.id == key["id"])
            ).first()
            hash_match = control.session.exec(
                select(ControlPlaneApiKey).where(ControlPlaneApiKey.key_hash == key["key_hash"])
            ).first()
            if hash_match is not None and hash_match.id != key["id"]:
                raise ValueError("control-plane key hash conflicts with a different principal")
            if existing is None:
                control.api_keys.create(
                    principal_id=key["id"], tenant_id=key["tenant_id"], key_hash=key["key_hash"],
                    issued_at=key["issued_at"], expires_at=key["expires_at"],
                )
                copied_keys += 1
            elif (existing.tenant_id != tenant_id or existing.key_hash != key["key_hash"]
                  or existing.revoked != key["revoked"]
                  or _utc(existing.issued_at) != key["issued_at"]
                  or _utc(existing.expires_at) != key["expires_at"]):
                raise ValueError("existing control-plane credential conflicts; copy aborted")
        for grant in grant_snapshot:
            existing = control.api_key_grants.get(
                principal_id=grant["principal_id"], tenant_id=grant["tenant_id"],
            )
            if existing is None:
                control.api_key_grants.create(**grant)
                copied_grants += 1
            elif (existing.roles != tuple(grant["roles"]) or existing.enabled != grant["enabled"]
                  or _utc(existing.expires_at) != grant["expires_at"]):
                raise ValueError("existing control-plane grant conflicts; copy aborted")
        return {"keys_copied": copied_keys, "grants_copied": copied_grants,
                "keys_total": len(key_snapshot), "grants_total": len(grant_snapshot)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Copy a tenant's API-key hashes and grants into the separate control database without deleting regional source records."
    )
    parser.add_argument("--tenant-id", required=True)
    args = parser.parse_args(argv)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("requires a private interactive terminal")
    from app.config import settings
    from app.persistence.session import control_session_factory, session_factory
    from app.persistence.control_auth_uow import ControlPlaneAuthUnitOfWork

    if settings.environment.lower() != "staging":
        parser.error("refused: ENVIRONMENT must be staging")
    if os.environ.get("CONTROL_PLANE_CREDENTIAL_MIGRATION_ENABLED", "").strip().lower() not in {"1", "true", "yes"}:
        parser.error("set CONTROL_PLANE_CREDENTIAL_MIGRATION_ENABLED=true for this staging operation")
    if not settings.control_database_url:
        parser.error("refused: CONTROL_DATABASE_URL must be configured")
    regional = urlsplit(settings.database_url)
    control = urlsplit(settings.control_database_url)
    if (regional.hostname or "").lower() == (control.hostname or "").lower() and regional.path == control.path:
        parser.error("regional and control databases must be separate")
    if not (regional.hostname or "").lower().endswith(".neon.tech") or not (control.hostname or "").lower().endswith(".neon.tech"):
        parser.error("staging credential migration requires separate Neon databases")

    confirm = input(f"Copy API-key hashes and grants for tenant {args.tenant_id!r} to control DB? Source rows will remain. [y/N] ").strip().lower()
    if confirm not in {"y", "yes"}:
        print("No credentials copied.")
        return 1
    try:
        result = copy_tenant_api_keys(
            tenant_id=args.tenant_id, regional_session_factory=session_factory,
            control_uow_factory=lambda: ControlPlaneAuthUnitOfWork(control_session_factory),
        )
    except ValueError as exc:
        parser.error(str(exc))
    print("Credential hashes and grants copied; source rows were not deleted.")
    print(f"New keys: {result['keys_copied']}; new grants: {result['grants_copied']}")
    print(f"Tenant totals: {result['keys_total']} keys; {result['grants_total']} grants.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
