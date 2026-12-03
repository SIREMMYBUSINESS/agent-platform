"""Protected GitHub Actions entrypoint for the fixed staging Tenant B setup.

This is intentionally not a general-purpose tenant administration CLI. It is
bound to one synthetic staging tenant, one approved region, and one operator.
GitHub's protected `staging` environment provides the required human approval.
"""

from __future__ import annotations

import argparse
import os
from urllib.parse import urlsplit

TENANT_ID = "tenant-isolation-qa-b-20261128"
HOME_REGION_ID = "eu-west-1"
ACTOR_ID = "ops-emmy"
CHANGE_REFERENCE = "staging-tenant-isolation-20261203"
APPROVAL_PHRASE = "PROVISION tenant-isolation-qa-b-20261128"


def _require_staging_database_pair(regional_url: str, control_url: str) -> None:
    regional = urlsplit(regional_url)
    control = urlsplit(control_url)
    regional_host = (regional.hostname or "").lower()
    control_host = (control.hostname or "").lower()
    regional_db = regional.path.strip("/").lower()
    control_db = control.path.strip("/").lower()

    if not regional_host.endswith(".neon.tech") or not control_host.endswith(".neon.tech"):
        raise RuntimeError("Both staging databases must be Neon PostgreSQL endpoints.")
    if regional_host != control_host:
        raise RuntimeError("Regional and control URLs must belong to the same approved staging Neon project.")
    if regional_db != "neondb" or control_db != "agent_platform_control_staging":
        raise RuntimeError("Database names do not match the approved staging database pair.")
    if regional_db == control_db:
        raise RuntimeError("Regional and control databases must be separate.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", required=True)
    args = parser.parse_args()

    if args.approval != APPROVAL_PHRASE:
        parser.error("The exact staging operation approval phrase is required.")
    if os.environ.get("GITHUB_ACTIONS", "").lower() != "true":
        parser.error("This entrypoint is only available inside GitHub Actions.")
    if os.environ.get("GITHUB_ENVIRONMENT") != "staging":
        parser.error("The protected GitHub staging environment is required.")
    if os.environ.get("ENVIRONMENT", "").lower() != "staging":
        parser.error("ENVIRONMENT must be staging.")
    if os.environ.get("TENANT_DIRECTORY_PROVISIONING_ENABLED", "").lower() != "true":
        parser.error("Tenant directory provisioning must be explicitly enabled.")
    if os.environ.get("CONTROL_PLANE_CREDENTIAL_MIGRATION_ENABLED", "").lower() != "true":
        parser.error("Control-plane credential copying must be explicitly enabled.")

    regional_url = os.environ.get("DATABASE_URL", "")
    control_url = os.environ.get("CONTROL_DATABASE_URL", "")
    if not regional_url or not control_url:
        parser.error("Both staging database secrets are required.")
    _require_staging_database_pair(regional_url, control_url)

    # Import only after all non-secret workflow/environment gates have passed.
    from app.config import settings
    from app.admin.provision_tenant_assignment import provision_tenant_assignment
    from app.admin.migrate_api_keys_to_control_plane import copy_tenant_api_keys
    from app.persistence.session import control_session_factory, session_factory
    from app.persistence.control_auth_uow import ControlPlaneAuthUnitOfWork

    if settings.environment.lower() != "staging":
        parser.error("Application settings do not identify the staging environment.")
    if settings.control_database_url is None:
        parser.error("The control database is not configured in application settings.")
    _require_staging_database_pair(settings.database_url, settings.control_database_url)

    assignment = provision_tenant_assignment(
        tenant_id=TENANT_ID,
        home_region_id=HOME_REGION_ID,
        actor_id=ACTOR_ID,
        change_reference=CHANGE_REFERENCE,
    )
    summary = copy_tenant_api_keys(
        tenant_id=TENANT_ID,
        actor_id=ACTOR_ID,
        change_reference=CHANGE_REFERENCE,
        regional_session_factory=session_factory,
        control_uow_factory=lambda: ControlPlaneAuthUnitOfWork(control_session_factory),
    )

    state = "created" if assignment["created"] else "already present"
    print(f"Tenant directory assignment: {state} ({TENANT_ID} -> {HOME_REGION_ID}).")
    print(
        "Credential copy completed; regional source rows were not modified. "
        f"New keys: {summary.keys_copied}; new grants: {summary.grants_copied}; "
        f"source totals: {summary.keys_total} keys and {summary.grants_total} grants."
    )
    print("No API-key material, hashes, database URLs, or customer records were emitted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
