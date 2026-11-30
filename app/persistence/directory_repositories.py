"""Persistence ports for minimal tenant routing-directory records.

The assignment audit repository deliberately exposes append and read operations
only. Audit rows are also protected by a PostgreSQL append-only trigger.
"""

from sqlmodel import Session, select

from app.persistence.models import TenantDatabaseAssignment, TenantDatabaseAssignmentAudit
from app.persistence.repositories import _database_call


class SQLTenantDatabaseAssignmentRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, *, tenant_id: str) -> TenantDatabaseAssignment | None:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            return None
        return _database_call(lambda: self._session.exec(select(TenantDatabaseAssignment).where(
            TenantDatabaseAssignment.tenant_id == tenant_id,
        )).first())

    def exists(self, *, tenant_id: str) -> bool:
        return self.get(tenant_id=tenant_id) is not None

    def create(self, *, tenant_id: str, home_region_id: str) -> TenantDatabaseAssignment:
        row = TenantDatabaseAssignment(tenant_id=tenant_id, home_region_id=home_region_id, status="active")
        self._session.add(row)
        _database_call(self._session.flush)
        return row

    def add_audit(
        self, *, tenant_id: str, actor_id: str, new_home_region_id: str,
        change_reference: str | None = None,
    ) -> TenantDatabaseAssignmentAudit:
        row = TenantDatabaseAssignmentAudit(
            tenant_id=tenant_id, action="assignment_provisioned", actor_id=actor_id,
            previous_home_region_id=None, new_home_region_id=new_home_region_id,
            previous_status=None, new_status="active", reason_code="initial_provisioning",
            change_reference=change_reference,
        )
        self._session.add(row)
        _database_call(self._session.flush)
        return row

    def audit(self, *, tenant_id: str, limit: int = 100) -> list[TenantDatabaseAssignmentAudit]:
        statement = (
            select(TenantDatabaseAssignmentAudit)
            .where(TenantDatabaseAssignmentAudit.tenant_id == tenant_id)
            .order_by(TenantDatabaseAssignmentAudit.created_at.desc(),
                      TenantDatabaseAssignmentAudit.id.desc())
            .limit(limit)
        )
        return _database_call(lambda: list(self._session.exec(statement).all()))


__all__ = ["SQLTenantDatabaseAssignmentRepository"]
