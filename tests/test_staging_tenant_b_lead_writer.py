from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.persistence.models import (
    ControlPlaneApiKey, ControlPlaneApiKeyGrant, ControlPlaneGrantChangeAudit,
    TenantDatabaseAssignment,
)
from scripts.staging_tenant_b_lead_writer import add_tenant_b_lead_writer, TENANT_ID, ROLE


def _factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    return engine, lambda: Session(engine)


def _seed(session_factory, *, revoked=False, key_expired=False, grant_enabled=True, grant_expired=False):
    now = datetime.now(UTC)
    with session_factory() as session:
        session.add(TenantDatabaseAssignment(
            tenant_id=TENANT_ID, home_region_id="eu-west-1", status="active",
        ))
        session.add(ControlPlaneApiKey(
            id="tenant-b-principal", tenant_id=TENANT_ID, key_hash="a" * 64,
            revoked=revoked, issued_at=now - timedelta(days=1),
            expires_at=now - timedelta(seconds=1) if key_expired else now + timedelta(days=5),
        ))
        session.flush()
        session.add(ControlPlaneApiKeyGrant(
            principal_id="tenant-b-principal", tenant_id=TENANT_ID,
            roles=["lead_reader", "conversation_reader"], enabled=grant_enabled,
            expires_at=now - timedelta(seconds=1) if grant_expired else now + timedelta(days=5),
        ))
        session.commit()


def test_adds_only_lead_writer_and_records_before_after_audit():
    engine, factory = _factory()
    _seed(factory)
    result = add_tenant_b_lead_writer(control_session_factory=factory)
    assert result == {"grants_changed": 1, "grants_unchanged": 0}
    with factory() as session:
        grant = session.exec(select(ControlPlaneApiKeyGrant)).one()
        assert grant.roles == ["lead_reader", "conversation_reader", ROLE]
        audit = session.exec(select(ControlPlaneGrantChangeAudit)).one()
        assert audit.tenant_id == TENANT_ID
        assert audit.principal_id == "tenant-b-principal"
        assert audit.actor_id == "ops-emmy"
        assert audit.role == ROLE
        assert audit.previous_roles == ["lead_reader", "conversation_reader"]
        assert audit.resulting_roles == ["lead_reader", "conversation_reader", ROLE]
        assert audit.change_reference == "staging-tenant-b-lead-writer-20261203"
    engine.dispose()


def test_operation_is_idempotent_and_does_not_duplicate_audit():
    engine, factory = _factory()
    _seed(factory)
    first = add_tenant_b_lead_writer(control_session_factory=factory)
    second = add_tenant_b_lead_writer(control_session_factory=factory)
    assert first["grants_changed"] == 1
    assert second == {"grants_changed": 0, "grants_unchanged": 1}
    with factory() as session:
        assert len(session.exec(select(ControlPlaneGrantChangeAudit)).all()) == 1
    engine.dispose()


@pytest.mark.parametrize("kwargs", [
    {"revoked": True},
    {"key_expired": True},
    {"grant_enabled": False},
    {"grant_expired": True},
])
def test_never_adds_role_to_revoked_expired_or_disabled_grants(kwargs):
    engine, factory = _factory()
    _seed(factory, **kwargs)
    result = add_tenant_b_lead_writer(control_session_factory=factory)
    assert result == {"grants_changed": 0, "grants_unchanged": 1}
    with factory() as session:
        grant = session.exec(select(ControlPlaneApiKeyGrant)).one()
        assert ROLE not in grant.roles
        assert session.exec(select(ControlPlaneGrantChangeAudit)).all() == []
    engine.dispose()


def test_refuses_missing_or_wrong_region_directory_assignment():
    engine, factory = _factory()
    with factory() as session:
        session.add(TenantDatabaseAssignment(
            tenant_id=TENANT_ID, home_region_id="us-east-1", status="active",
        ))
        session.commit()
    with pytest.raises(RuntimeError, match="active eu-west-1"):
        add_tenant_b_lead_writer(control_session_factory=factory)
    engine.dispose()
