from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.auth.api_keys import generate_api_key, hash_api_key
from app.auth.dependencies import _resolve_control_plane_api_key
from app.auth.principal_resolver import PrincipalResolver
from app.persistence.models import (
    ApiKey, ApiKeyGrant, ControlPlaneApiKey, ControlPlaneApiKeyGrant,
    Tenant, TenantDatabaseAssignment,
)
from app.persistence.control_auth_uow import ControlPlaneAuthUnitOfWork
from app.persistence.control_auth_repositories import (
    SQLControlPlaneApiKeyRepository, SQLControlPlaneApiKeyGrantRepository,
)
from app.admin.migrate_api_keys_to_control_plane import copy_tenant_api_keys


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    return engine


def test_control_plane_credentials_have_no_customer_tenant_foreign_keys():
    key_fks = ControlPlaneApiKey.__table__.foreign_key_constraints
    grant_fks = ControlPlaneApiKeyGrant.__table__.foreign_key_constraints
    assert not key_fks
    assert len(grant_fks) == 1
    assert {fk.target_fullname for constraint in grant_fks for fk in constraint.elements} == {
        "control_plane_api_keys.tenant_id", "control_plane_api_keys.id",
    }


def test_control_plane_resolver_checks_hash_assignment_and_grant():
    engine = _engine()
    raw = generate_api_key()
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(TenantDatabaseAssignment(
            tenant_id="directory-tenant", home_region_id="us-east-1", status="active",
        ))
        session.add(ControlPlaneApiKey(
            id="key-principal", tenant_id="directory-tenant", key_hash=hash_api_key(raw),
            revoked=False, issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(days=1),
        ))
        session.flush()
        session.add(ControlPlaneApiKeyGrant(
            principal_id="key-principal", tenant_id="directory-tenant",
            roles=["lead_reader"], enabled=True, expires_at=now + timedelta(days=1),
        ))
        session.commit()
    with ControlPlaneAuthUnitOfWork(lambda: Session(engine)) as uow:
        principal = PrincipalResolver(
            credentials=__import__("app.auth.api_keys", fromlist=["ApiKeyVerifier"]).ApiKeyVerifier(uow.api_keys),
            tenants=uow.tenant_database_assignments, grants=uow.api_key_grants,
        ).resolve(raw)
    assert principal.tenant_id == "directory-tenant"
    assert principal.principal_id == "key-principal"
    assert principal.roles == ("lead_reader",)
    engine.dispose()


@pytest.mark.parametrize("state,expected", [
    ("revoked", "authentication"), ("expired_key", "authentication"),
    ("disabled_grant", "authorization"), ("expired_grant", "authorization"),
    ("missing_grant", "authorization"),
])
def test_control_plane_auth_rejects_revoked_expired_and_invalid_grants(state, expected):
    from app.auth.api_keys import ApiKeyVerifier
    from app.auth.principal_resolver import AuthenticationError, AuthorizationError

    engine = _engine()
    raw = generate_api_key()
    now = datetime.now(UTC)
    key = ControlPlaneApiKey(
        id="principal-1", tenant_id="tenant-1", key_hash=hash_api_key(raw),
        revoked=state == "revoked", issued_at=now - timedelta(days=2),
        expires_at=now - timedelta(seconds=1) if state == "expired_key" else now + timedelta(days=2),
    )
    with Session(engine) as session:
        session.add(TenantDatabaseAssignment(tenant_id="tenant-1", home_region_id="us-east-1", status="active"))
        session.add(key)
        session.flush()
        if state != "missing_grant":
            session.add(ControlPlaneApiKeyGrant(
                principal_id="principal-1", tenant_id="tenant-1", roles=["lead_reader"],
                enabled=state != "disabled_grant",
                expires_at=now - timedelta(seconds=1) if state == "expired_grant" else now + timedelta(days=1),
            ))
        session.commit()
    with ControlPlaneAuthUnitOfWork(lambda: Session(engine)) as uow:
        resolver = PrincipalResolver(
            credentials=ApiKeyVerifier(uow.api_keys), tenants=uow.tenant_database_assignments,
            grants=uow.api_key_grants,
        )
        with pytest.raises(AuthenticationError if expected == "authentication" else AuthorizationError):
            resolver.resolve(raw)
    engine.dispose()


def test_control_plane_auth_route_does_not_read_regional_api_key_tables(monkeypatch):
    import app.auth.dependencies as dependencies

    control_engine, regional_engine = _engine(), _engine()
    raw = generate_api_key()
    now = datetime.now(UTC)
    with Session(control_engine) as session:
        session.add(TenantDatabaseAssignment(tenant_id="cp-tenant", home_region_id="us-east-1", status="active"))
        session.add(ControlPlaneApiKey(
            id="cp-key", tenant_id="cp-tenant", key_hash=hash_api_key(raw),
            revoked=False, issued_at=now - timedelta(seconds=1), expires_at=now + timedelta(days=1),
        ))
        session.flush()
        session.add(ControlPlaneApiKeyGrant(
            principal_id="cp-key", tenant_id="cp-tenant", roles=["lead_reader"], enabled=True,
        ))
        session.commit()
    regional_queries = []
    event.listen(regional_engine, "before_cursor_execute", lambda *args: regional_queries.append(args[2]))
    monkeypatch.setattr(dependencies, "control_session_factory", lambda: Session(control_engine))
    monkeypatch.setattr(dependencies, "session_factory", lambda: Session(regional_engine))
    monkeypatch.setattr(dependencies.settings, "control_plane_api_keys_enabled", True)
    monkeypatch.setattr(dependencies.settings, "tenant_region_routing_enabled", True)
    monkeypatch.setattr(dependencies.settings, "control_database_url", "postgresql://control.invalid/control")
    monkeypatch.setattr(dependencies.settings, "database_region_id", "us-east-1")
    monkeypatch.setattr(dependencies.settings, "deployment_region_id", "us-east-1")
    monkeypatch.setattr(dependencies.RegionService, "assert_runtime_data_access", lambda *args, **kwargs: None)
    from starlette.requests import Request
    request = Request({"type": "http", "method": "GET", "path": "/test", "headers": []})
    credential = HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw)
    principal = _resolve_control_plane_api_key(request, raw)
    assert principal.tenant_id == "cp-tenant"
    assert request.state.principal_tenant_id == "cp-tenant"
    assert regional_queries == []
    control_engine.dispose()
    regional_engine.dispose()


def test_control_plane_credential_copy_is_idempotent_and_non_destructive():
    regional_engine, control_engine = _engine(), _engine()
    raw = generate_api_key()
    now = datetime.now(UTC)
    with Session(regional_engine) as source:
        source.add(Tenant(id="copy-tenant", name="Source tenant"))
        source.flush()
        source.add(ApiKey(id="copy-key", tenant_id="copy-tenant", key_hash=hash_api_key(raw),
                         revoked=False, issued_at=now, expires_at=now + timedelta(days=5)))
        source.flush()
        source.add(ApiKeyGrant(principal_id="copy-key", tenant_id="copy-tenant",
                              roles=["lead_reader"], enabled=True, expires_at=now + timedelta(days=5)))
        source.commit()
    with Session(control_engine) as control:
        control.add(TenantDatabaseAssignment(tenant_id="copy-tenant", home_region_id="us-east-1", status="active"))
        control.commit()
    control_factory = lambda: ControlPlaneAuthUnitOfWork(lambda: Session(control_engine))
    first = copy_tenant_api_keys(tenant_id="copy-tenant", regional_session_factory=lambda: Session(regional_engine),
                                 control_uow_factory=control_factory)
    second = copy_tenant_api_keys(tenant_id="copy-tenant", regional_session_factory=lambda: Session(regional_engine),
                                  control_uow_factory=control_factory)
    assert first == {"keys_copied": 1, "grants_copied": 1, "keys_total": 1, "grants_total": 1}
    assert second == {"keys_copied": 0, "grants_copied": 0, "keys_total": 1, "grants_total": 1}
    with Session(control_engine) as control:
        cpkey = control.exec(select(ControlPlaneApiKey)).one()
        cpgrant = control.exec(select(ControlPlaneApiKeyGrant)).one()
        assert cpkey.key_hash == hash_api_key(raw)
        assert raw not in str(cpkey.model_dump())
        assert cpgrant.roles == ["lead_reader"]
    with Session(regional_engine) as source:
        assert source.exec(select(ApiKey)).one().key_hash == hash_api_key(raw)
        assert source.exec(select(ApiKeyGrant)).one().roles == ["lead_reader"]
    regional_engine.dispose()
    control_engine.dispose()
