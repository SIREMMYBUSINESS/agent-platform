import io
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from starlette.requests import Request
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app.auth.api_keys import ApiKeyVerifier, generate_api_key, hash_api_key
from app.auth.dependencies import _resolve_control_plane_api_key
from app.observability.request_context import current_request_context
from app.auth.principal_resolver import PrincipalResolver
from app.persistence.models import (
    ApiKey, ApiKeyGrant, ControlPlaneApiKey, ControlPlaneApiKeyGrant,
    ControlPlaneCredentialCopyAudit, Tenant, TenantDatabaseAssignment,
)
from app.persistence.control_auth_uow import ControlPlaneAuthUnitOfWork
from app.admin.migrate_api_keys_to_control_plane import CopySummary, copy_tenant_api_keys, main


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
            credentials=ApiKeyVerifier(uow.api_keys),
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
    request = Request({"type": "http", "method": "GET", "path": "/test", "headers": []})
    context_token = current_request_context.set(None)
    try:
        principal = _resolve_control_plane_api_key(request, raw)
    finally:
        current_request_context.reset(context_token)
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
                         revoked=True, issued_at=now, expires_at=now + timedelta(days=5)))
        source.flush()
        source.add(ApiKeyGrant(principal_id="copy-key", tenant_id="copy-tenant",
                              roles=["lead_reader"], enabled=True, expires_at=now + timedelta(days=5)))
        source.commit()
    with Session(control_engine) as control:
        control.add(TenantDatabaseAssignment(tenant_id="copy-tenant", home_region_id="us-east-1", status="active"))
        control.commit()
    control_factory = lambda: ControlPlaneAuthUnitOfWork(lambda: Session(control_engine))
    first = copy_tenant_api_keys(tenant_id="copy-tenant", actor_id="operator-test", regional_session_factory=lambda: Session(regional_engine),
                                 control_uow_factory=control_factory)
    second = copy_tenant_api_keys(tenant_id="copy-tenant", actor_id="operator-test", regional_session_factory=lambda: Session(regional_engine),
                                  control_uow_factory=control_factory)
    assert first == CopySummary(keys_copied=1, grants_copied=1, keys_total=1, grants_total=1)
    assert second == CopySummary(keys_copied=0, grants_copied=0, keys_total=1, grants_total=1)
    with Session(control_engine) as control:
        audits = control.exec(select(ControlPlaneCredentialCopyAudit).order_by(ControlPlaneCredentialCopyAudit.created_at)).all()
        assert len(audits) == 2
        assert sorted(row.keys_copied for row in audits) == [0, 1]
        assert all(row.actor_id == "operator-test" for row in audits)
        cpkey = control.exec(select(ControlPlaneApiKey)).one()
        cpgrant = control.exec(select(ControlPlaneApiKeyGrant)).one()
        assert cpkey.key_hash == hash_api_key(raw)
        assert cpkey.revoked is True
        assert raw not in str(cpkey.model_dump())
        assert cpgrant.roles == ["lead_reader"]
    with Session(regional_engine) as source:
        assert source.exec(select(ApiKey)).one().key_hash == hash_api_key(raw)
        assert source.exec(select(ApiKeyGrant)).one().roles == ["lead_reader"]
    regional_engine.dispose()
    control_engine.dispose()

def test_control_plane_api_key_wrong_region_rejected_before_regional_db_access(monkeypatch):
    import app.auth.dependencies as dependencies

    control_engine, regional_engine = _engine(), _engine()
    raw = generate_api_key()
    now = datetime.now(UTC)
    with Session(control_engine) as session:
        session.add(TenantDatabaseAssignment(tenant_id="cross-region", home_region_id="eu-west-1", status="active"))
        session.add(ControlPlaneApiKey(
            id="cross-key", tenant_id="cross-region", key_hash=hash_api_key(raw),
            revoked=False, issued_at=now - timedelta(seconds=1), expires_at=now + timedelta(days=1),
        ))
        session.flush()
        session.add(ControlPlaneApiKeyGrant(
            principal_id="cross-key", tenant_id="cross-region", roles=["lead_reader"], enabled=True,
        ))
        session.commit()
    regional_queries = []
    event.listen(regional_engine, "before_cursor_execute", lambda *args: regional_queries.append(args[2]))
    monkeypatch.setattr(dependencies, "control_session_factory", lambda: Session(control_engine))
    monkeypatch.setattr(dependencies, "session_factory", lambda: Session(regional_engine))
    monkeypatch.setattr(dependencies.settings, "control_plane_api_keys_enabled", True)
    monkeypatch.setattr(dependencies.settings, "tenant_region_routing_enabled", False)
    monkeypatch.setattr(dependencies.settings, "control_database_url", "postgresql://control.invalid/control")
    monkeypatch.setattr(dependencies.settings, "database_region_id", "us-east-1")
    monkeypatch.setattr(dependencies.settings, "deployment_region_id", "us-east-1")
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    with pytest.raises(HTTPException) as rejected:
        _resolve_control_plane_api_key(request, raw)
    assert rejected.value.status_code == 421
    assert rejected.value.headers["X-Tenant-Home-Region"] == "eu-west-1"
    assert regional_queries == []
    control_engine.dispose()
    regional_engine.dispose()


def test_control_plane_copy_conflict_rolls_back_new_rows_and_audit():
    regional_engine, control_engine = _engine(), _engine()
    raw = generate_api_key()
    now = datetime.now(UTC)
    with Session(regional_engine) as source:
        source.add(Tenant(id="conflict-tenant", name="Conflict"))
        source.flush()
        source.add(ApiKey(id="conflict-key", tenant_id="conflict-tenant", key_hash=hash_api_key(raw),
                         revoked=False, issued_at=now, expires_at=now + timedelta(days=2)))
        source.flush()
        source.add(ApiKeyGrant(principal_id="conflict-key", tenant_id="conflict-tenant",
                              roles=["lead_reader"], enabled=True, expires_at=now + timedelta(days=2)))
        source.commit()
    with Session(control_engine) as control:
        control.add(TenantDatabaseAssignment(tenant_id="conflict-tenant", home_region_id="us-east-1", status="active"))
        control.add(ControlPlaneApiKey(
            id="conflict-key", tenant_id="conflict-tenant", key_hash=hash_api_key(raw),
            revoked=False, issued_at=now, expires_at=now + timedelta(days=2),
        ))
        control.flush()
        control.add(ControlPlaneApiKeyGrant(
            principal_id="conflict-key", tenant_id="conflict-tenant",
            roles=["conversation_reader"], enabled=True, expires_at=now + timedelta(days=2),
        ))
        control.commit()
    control_factory = lambda: ControlPlaneAuthUnitOfWork(lambda: Session(control_engine))
    with pytest.raises(ValueError, match="grant conflicts"):
        copy_tenant_api_keys(
            tenant_id="conflict-tenant", actor_id="test-operator",
            regional_session_factory=lambda: Session(regional_engine), control_uow_factory=control_factory,
        )
    with Session(control_engine) as control:
        assert len(control.exec(select(ControlPlaneApiKey)).all()) == 1
        assert len(control.exec(select(ControlPlaneApiKeyGrant)).all()) == 1
        assert control.exec(select(ControlPlaneCredentialCopyAudit)).all() == []
    regional_engine.dispose()
    control_engine.dispose()

def test_control_plane_credential_copy_cli_prints_only_non_sensitive_counts(monkeypatch):
    regional_engine, control_engine = _engine(), _engine()
    raw = generate_api_key()
    key_hash = hash_api_key(raw)
    tenant_id = "cli-copy-tenant"
    now = datetime.now(UTC)
    with Session(regional_engine) as source:
        source.add(Tenant(id=tenant_id, name="CLI copy tenant"))
        source.flush()
        source.add(ApiKey(
            id="cli-copy-key", tenant_id=tenant_id, key_hash=key_hash,
            revoked=False, issued_at=now, expires_at=now + timedelta(days=2),
        ))
        source.flush()
        source.add(ApiKeyGrant(
            principal_id="cli-copy-key", tenant_id=tenant_id, roles=["lead_reader"],
            enabled=True, expires_at=now + timedelta(days=2),
        ))
        source.commit()
    with Session(control_engine) as control:
        control.add(TenantDatabaseAssignment(
            tenant_id=tenant_id, home_region_id="us-east-1", status="active",
        ))
        control.commit()

    from app.config import settings
    monkeypatch.setattr(settings, "environment", "staging")
    monkeypatch.setattr(
        settings, "database_url",
        "postgresql://regional-user:REGIONAL_PASSWORD_SENTINEL@regional-db.neon.tech/regional",
    )
    monkeypatch.setattr(
        settings, "control_database_url",
        "postgresql://control-user:CONTROL_PASSWORD_SENTINEL@control-db.neon.tech/control",
    )
    monkeypatch.setenv("CONTROL_PLANE_CREDENTIAL_MIGRATION_ENABLED", "true")
    monkeypatch.setattr(
        "app.persistence.session.session_factory", lambda: Session(regional_engine),
    )
    monkeypatch.setattr(
        "app.persistence.session.control_session_factory", lambda: Session(control_engine),
    )
    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")

    class _TTYStream(io.StringIO):
        def isatty(self):
            return True

    stdout = _TTYStream()
    monkeypatch.setattr(sys, "stdin", _TTYStream())
    monkeypatch.setattr(sys, "stdout", stdout)
    try:
        assert main([
            "--tenant-id", tenant_id,
            "--actor-id", "operator-cli-test",
        ]) == 0
        output = stdout.getvalue()
    finally:
        regional_engine.dispose()
        control_engine.dispose()

    assert output == (
        "Credential hashes/grants copied and audit appended; regional source rows remain unchanged.\n"
        "New keys: 1; new grants: 1\n"
        "Tenant totals: 1 keys; 1 grants.\n"
    )
    assert "://" not in output
    assert "REGIONAL_PASSWORD_SENTINEL" not in output
    assert "CONTROL_PASSWORD_SENTINEL" not in output
    assert key_hash not in output
    assert raw not in output

