"""Operator-only provisioning of tenant home-region directory assignments."""

from __future__ import annotations

import re

from sqlalchemy.exc import IntegrityError

from app.regions.catalog import get_region


class TenantDirectoryConflict(ValueError):
    """The tenant already has a different or non-active directory assignment."""


class TenantDirectoryProvisioningService:
    """Create an initial assignment and immutable audit in one transaction."""

    def __init__(self, *, uow_factory):
        self._uow_factory = uow_factory

    def provision_assignment(
        self,
        *,
        tenant_id: str,
        home_region_id: str,
        actor_id: str,
        change_reference: str | None = None,
    ) -> dict:
        tenant_id = self._validate_identifier(tenant_id, "tenant_id", 160)
        actor_id = self._validate_identifier(actor_id, "actor_id", 128)
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", actor_id) is None:
            raise ValueError("actor_id must be a stable operator ID, not an email address")
        home_region_id = get_region(home_region_id).region_id

        if change_reference is not None:
            change_reference = change_reference.strip()
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{2,79}", change_reference):
                raise ValueError("change_reference must be a 3-80 character ticket/reference ID")

        try:
            with self._uow_factory() as uow:
                repository = uow.tenant_database_assignments
                existing = repository.get(tenant_id=tenant_id)
                if existing is not None:
                    if existing.home_region_id == home_region_id and existing.status == "active":
                        return self._view(existing, created=False)
                    raise TenantDirectoryConflict(
                        "tenant already has a conflicting or non-active home-region assignment"
                    )

                assignment = repository.create(
                    tenant_id=tenant_id,
                    home_region_id=home_region_id,
                )
                repository.add_audit(
                    tenant_id=tenant_id,
                    actor_id=actor_id,
                    new_home_region_id=home_region_id,
                    change_reference=change_reference,
                )
                return self._view(assignment, created=True)
        except IntegrityError:
            raise TenantDirectoryConflict(
                "tenant already has a directory assignment; inspect it before retrying"
            ) from None

    def assignment_audit(self, *, tenant_id: str, limit: int = 100) -> list[dict]:
        tenant_id = self._validate_identifier(tenant_id, "tenant_id", 160)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._uow_factory() as uow:
            rows = uow.tenant_database_assignments.audit(tenant_id=tenant_id, limit=limit)
            return [
                {
                    "id": row.id,
                    "tenant_id": row.tenant_id,
                    "action": row.action,
                    "actor_id": row.actor_id,
                    "previous_home_region_id": row.previous_home_region_id,
                    "new_home_region_id": row.new_home_region_id,
                    "previous_status": row.previous_status,
                    "new_status": row.new_status,
                    "reason_code": row.reason_code,
                    "change_reference": row.change_reference,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    @staticmethod
    def _validate_identifier(value: str, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized or len(normalized) > max_length or any(ch.isspace() for ch in normalized):
            raise ValueError(f"{field} must be a nonblank identifier of at most {max_length} characters")
        return normalized

    @staticmethod
    def _view(row, *, created: bool) -> dict:
        return {
            "tenant_id": row.tenant_id,
            "home_region_id": row.home_region_id,
            "status": row.status,
            "created_at": row.created_at,
            "created": created,
        }
