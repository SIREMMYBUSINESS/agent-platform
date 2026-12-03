"""Protected, fixed-scope provisioning of Tenant A's existing staging API keys.

Copies only credential hashes and grants into the control database and creates
the tenant's control-directory assignment. Regional source rows are unchanged.
"""
from __future__ import annotations

import argparse
import os
from urllib.parse import urlsplit

TENANT_ID = "staging-queue-smoke-45c0655207074c0296ca853a4f32fbe3"
HOME_REGION_ID = "eu-west-1"
ACTOR_ID = "ops-emmy"
CHANGE_REFERENCE = "staging-tenant-a-control-auth-20261203"
APPROVAL_PHRASE = "PROVISION tenant-a-control-auth staging-queue-smoke-45c0655207074c0296ca853a4f32fbe3"


def _validate_database_pair(regional_url: str, control_url: str) -> None:
    regional, control = urlsplit(regional_url), urlsplit(control_url)
    regional_host = (regional.hostname or "").lower()
    control_host = (control.hostname or "").lower()
    if not regional_host.endswith(".neon.tech") or regional_host != control_host:
        raise RuntimeError("Both endpoints must belong to the same staging Neon project.")
    if regional.path.strip("/") != "neondb":
        raise RuntimeError("Unexpected regional staging database.")
    if control.path.strip("/") != "agent_platform_control_staging":
        raise RuntimeError("Unexpected control staging database.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", required=True)
    args = parser.parse_args()
    if args.approval != APPROVAL_PHRASE:
        parser.error("The exact Tenant A staging approval phrase is required.")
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
    _validate_database_pair(regional_url, control_url)

    from app.config import settings
    from app.admin.provision_tenant_assignment import provision_tenant_assignment
    from app.admin.migrate_api_keys_to_control_plane import copy_tenant_api_keys
    from app.persistence.session import control_session_factory, session_factory
    from app.persistence.control_auth_uow import ControlPlaneAuthUnitOfWork

    if settings.environment.lower() != "staging" or not settings.control_database_url:
        parser.error("Application settings must identify staging and configure the control database.")
    _validate_database_pair(settings.database_url, settings.control_database_url)

    assignment = provision_tenant_assignment(
        tenant_id=TENANT_ID, home_region_id=HOME_REGION_ID,
        actor_id=ACTOR_ID, change_reference=CHANGE_REFERENCE,
    )
    summary = copy_tenant_api_keys(
        tenant_id=TENANT_ID, actor_id=ACTOR_ID,
        change_reference=CHANGE_REFERENCE,
        regional_session_factory=session_factory,
        control_uow_factory=lambda: ControlPlaneAuthUnitOfWork(control_session_factory),
    )
    state = "created" if assignment["created"] else "already present"
    print(f"Tenant A control-directory assignment: {state}; region={HOME_REGION_ID}.")
    print(
        "Tenant A credential copy completed; regional source rows remain unchanged. "
        f"New keys: {summary.keys_copied}; new grants: {summary.grants_copied}; "
        f"source totals: {summary.keys_total} keys and {summary.grants_total} grants."
    )
    if summary.keys_total < 1 or summary.grants_total < 1:
        raise RuntimeError("Tenant A has no source API-key credentials/grants to authenticate.")
    print("No API-key material, hashes, database URLs, or customer records were emitted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
