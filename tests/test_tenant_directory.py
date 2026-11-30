from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.persistence.models import Tenant, TenantDatabaseAssignment, TenantDatabaseAssignmentAudit
from app.persistence.unit_of_work import UnitOfWork
from app.regions.directory_service import TenantDirectoryConflict, TenantDirectoryProvisioningService


@pytest.fixture
def directory_service():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    service = TenantDirectoryProvisioningService(
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
    )
    try:
        yield service, engine
    finally:
        engine.dispose()


def test_assignment_provisioning_is_idempotent_and_audited_without_customer_fk(directory_service):
    service, engine = directory_service
    tenant_id = f"tenant-{uuid4()}"
    result = service.provision_assignment(
        tenant_id=tenant_id,
        home_region_id="eu-west-1",
        actor_id="ops-automation",
        change_reference="OPS-2026-041",
    )
    assert result["created"] is True
    assert result["tenant_id"] == tenant_id
    assert result["home_region_id"] == "eu-west-1"
    assert result["status"] == "active"

    duplicate = service.provision_assignment(
        tenant_id=tenant_id,
        home_region_id="eu-west-1",
        actor_id="ops-automation",
        change_reference="OPS-2026-041",
    )
    assert duplicate["created"] is False

    with Session(engine) as session:
        assert session.get(Tenant, tenant_id) is None
        assignments = session.exec(select(TenantDatabaseAssignment)).all()
        audits = session.exec(select(TenantDatabaseAssignmentAudit)).all()
        assert len(assignments) == 1
        assert len(audits) == 1
        assert assignments[0].status == "active"
        assert audits[0].action == "assignment_provisioned"
        assert audits[0].reason_code == "initial_provisioning"
        assert audits[0].actor_id == "ops-automation"
        assert audits[0].previous_home_region_id is None
        assert audits[0].new_home_region_id == "eu-west-1"
        assert audits[0].change_reference == "OPS-2026-041"
        assert not TenantDatabaseAssignment.__table__.foreign_keys
        assert not TenantDatabaseAssignmentAudit.__table__.foreign_keys


def test_assignment_provisioning_rejects_conflicting_existing_region(directory_service):
    service, engine = directory_service
    tenant_id = f"tenant-{uuid4()}"
    service.provision_assignment(
        tenant_id=tenant_id,
        home_region_id="eu-west-1",
        actor_id="ops-automation",
    )
    with pytest.raises(TenantDirectoryConflict):
        service.provision_assignment(
            tenant_id=tenant_id,
            home_region_id="us-east-1",
            actor_id="ops-automation",
        )
    with Session(engine) as session:
        assert len(session.exec(select(TenantDatabaseAssignment)).all()) == 1
        assert len(session.exec(select(TenantDatabaseAssignmentAudit)).all()) == 1


@pytest.mark.parametrize(
    "values",
    [
        {"tenant_id": " ", "home_region_id": "eu-west-1", "actor_id": "ops"},
        {"tenant_id": "tenant-a", "home_region_id": "unknown-region", "actor_id": "ops"},
        {"tenant_id": "tenant-a", "home_region_id": "eu-west-1", "actor_id": "operator@example.com"},
        {"tenant_id": "tenant-a", "home_region_id": "eu-west-1", "actor_id": "ops", "change_reference": "x"},
    ],
)
def test_assignment_provisioning_rejects_invalid_directory_inputs(directory_service, values):
    service, engine = directory_service
    with pytest.raises(ValueError):
        service.provision_assignment(**values)
    with Session(engine) as session:
        assert session.exec(select(TenantDatabaseAssignment)).all() == []
        assert session.exec(select(TenantDatabaseAssignmentAudit)).all() == []


def test_assignment_and_audit_are_one_transaction(directory_service, monkeypatch):
    from app.persistence.directory_repositories import SQLTenantDatabaseAssignmentRepository

    service, engine = directory_service

    def fail_audit(self, **_kwargs):
        raise RuntimeError("audit append failed")

    monkeypatch.setattr(SQLTenantDatabaseAssignmentRepository, "add_audit", fail_audit)
    with pytest.raises(RuntimeError, match="audit append failed"):
        service.provision_assignment(
            tenant_id=f"tenant-{uuid4()}",
            home_region_id="eu-west-1",
            actor_id="ops-automation",
        )
    with Session(engine) as session:
        assert session.exec(select(TenantDatabaseAssignment)).all() == []
        assert session.exec(select(TenantDatabaseAssignmentAudit)).all() == []


def test_assignment_audit_query_is_tenant_scoped(directory_service):
    service, _ = directory_service
    first, second = f"tenant-{uuid4()}", f"tenant-{uuid4()}"
    for tenant_id in (first, second):
        service.provision_assignment(
            tenant_id=tenant_id,
            home_region_id="eu-west-1",
            actor_id="ops-automation",
        )
    audit = service.assignment_audit(tenant_id=first)
    assert len(audit) == 1
    assert audit[0]["tenant_id"] == first


def test_assignment_audit_limit_is_bounded(directory_service):
    service, _ = directory_service
    with pytest.raises(ValueError):
        service.assignment_audit(tenant_id="tenant-a", limit=0)
    with pytest.raises(ValueError):
        service.assignment_audit(tenant_id="tenant-a", limit=501)
