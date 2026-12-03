"""Tenant-default business selection and endpoint isolation regressions."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.main import app
from app.auth.dependencies import get_authenticated_principal
from app.persistence.models import Business, Contact, Tenant
from app.persistence.unit_of_work import UnitOfWork
from app.routes.campaigns import get_campaign_service
from app.routes.contact_conversations import get_contact_timeline_service
from app.routes.leads import get_lead_import_service
from app.security import AuthenticatedPrincipal
from app.services.business_scope import (
    BusinessScopeConfigurationError,
    BusinessScopeNotFoundError,
    resolve_tenant_business,
)
from app.services.campaign_service import CampaignService
from app.services.contact_timeline_service import ContactTimelineService
from app.services.lead_import_service import LeadImportService


@pytest.fixture
def business_scope_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    event.listen(engine, "connect", lambda conn, record: conn.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    try:
        yield engine
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _add_tenant(engine, *, tenant_id: str, business_ids: tuple[str, ...] = (), default: str | None = None):
    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name=f"Test {tenant_id}"))
        session.flush()
        for business_id in business_ids:
            session.add(Business(
                id=business_id, tenant_id=tenant_id, name=f"Business {business_id}",
                vertical="general", timezone="UTC",
            ))
        session.flush()
        if default:
            tenant = session.get(Tenant, tenant_id)
            tenant.default_business_id = default
        session.commit()


def _principal(tenant_id: str, *roles: str) -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(
        principal_id=f"test-{tenant_id}", tenant_id=tenant_id,
        roles=tuple(roles), auth_source="test", issued_at=datetime.now(UTC),
    )


def test_business_resolver_prefers_tenant_default_over_legacy_and_isolates_tenants(
    business_scope_db, caplog,
):
    engine = business_scope_db
    tenant_one, tenant_two = f"tenant-{uuid4()}", f"tenant-{uuid4()}"
    one_default, one_other = f"business-{uuid4()}", f"business-{uuid4()}"
    two_default = f"business-{uuid4()}"
    _add_tenant(engine, tenant_id=tenant_one, business_ids=(one_default, one_other), default=one_default)
    _add_tenant(engine, tenant_id=tenant_two, business_ids=(two_default,), default=two_default)

    def resolve(tenant_id: str, legacy_id: str):
        with UnitOfWork(lambda: Session(engine)) as uow:
            return resolve_tenant_business(
                uow, tenant_id=tenant_id, operation="test_scope", legacy_business_id=legacy_id,
            ).id

    assert resolve(tenant_one, one_other) == one_default
    assert resolve(tenant_two, one_default) == two_default
    assert not [record for record in caplog.records if "legacy_fallback_used" in record.message]


def test_business_resolver_fails_closed_for_zero_and_multiple_businesses(business_scope_db):
    engine = business_scope_db
    empty_tenant = f"tenant-{uuid4()}"
    ambiguous_tenant = f"tenant-{uuid4()}"
    business_one, business_two = f"business-{uuid4()}", f"business-{uuid4()}"
    _add_tenant(engine, tenant_id=empty_tenant)
    _add_tenant(engine, tenant_id=ambiguous_tenant, business_ids=(business_one, business_two))

    with UnitOfWork(lambda: Session(engine)) as uow:
        with pytest.raises(BusinessScopeNotFoundError):
            resolve_tenant_business(uow, tenant_id=empty_tenant, operation="test_scope")
    with UnitOfWork(lambda: Session(engine)) as uow:
        with pytest.raises(BusinessScopeConfigurationError, match="multiple businesses"):
            resolve_tenant_business(
                uow, tenant_id=ambiguous_tenant, operation="test_scope", legacy_business_id=business_one,
            )


def test_legacy_fallback_is_logged_for_each_single_business_resolution(business_scope_db, caplog):
    engine = business_scope_db
    tenant_id, business_id = f"tenant-{uuid4()}", f"business-{uuid4()}"
    _add_tenant(engine, tenant_id=tenant_id, business_ids=(business_id,))

    for _ in range(2):
        with UnitOfWork(lambda: Session(engine)) as uow:
            assert resolve_tenant_business(
                uow, tenant_id=tenant_id, operation="legacy_fallback_test", legacy_business_id=business_id,
            ).id == business_id

    warnings = [record for record in caplog.records if "legacy_fallback_used" in record.message]
    assert len(warnings) == 2
    assert all("operation=legacy_fallback_test" in record.message for record in warnings)
    assert all(tenant_id not in record.message and business_id not in record.message for record in warnings)


def test_leads_endpoint_returns_404_503_and_200_from_tenant_business_state(business_scope_db):
    engine = business_scope_db
    empty_tenant, multi_tenant, default_tenant = (f"tenant-{uuid4()}" for _ in range(3))
    default_business = f"business-{uuid4()}"
    _add_tenant(engine, tenant_id=empty_tenant)
    _add_tenant(
        engine, tenant_id=multi_tenant,
        business_ids=(f"business-{uuid4()}", f"business-{uuid4()}"),
    )
    _add_tenant(engine, tenant_id=default_tenant,
                business_ids=(default_business,), default=default_business)

    tenant_holder = {"id": empty_tenant}
    app.dependency_overrides[get_authenticated_principal] = lambda: _principal(
        tenant_holder["id"], "lead_reader",
    )
    app.dependency_overrides[get_lead_import_service] = lambda: LeadImportService(
        trusted_tenant_id=tenant_holder["id"], trusted_business_id=None,
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
    )
    try:
        with TestClient(app) as client:
            tenant_holder["id"] = empty_tenant
            assert client.get("/leads").status_code == 404
            tenant_holder["id"] = multi_tenant
            assert client.get("/leads").status_code == 503
            tenant_holder["id"] = default_tenant
            response = client.get("/leads")
            assert response.status_code == 200
            assert response.json()["items"] == []
    finally:
        app.dependency_overrides.clear()


def test_contact_timeline_endpoint_uses_default_and_fails_closed(business_scope_db):
    engine = business_scope_db
    empty_tenant, multi_tenant, default_tenant = (f"tenant-{uuid4()}" for _ in range(3))
    default_business = f"business-{uuid4()}"
    multi_businesses = (f"business-{uuid4()}", f"business-{uuid4()}")
    _add_tenant(engine, tenant_id=empty_tenant)
    _add_tenant(engine, tenant_id=multi_tenant, business_ids=multi_businesses)
    _add_tenant(engine, tenant_id=default_tenant,
                business_ids=(default_business,), default=default_business)
    contact_id = f"contact-{uuid4()}"
    with Session(engine) as session:
        session.add(Contact(
            id=contact_id, tenant_id=default_tenant, business_id=default_business,
            full_name="Timeline test contact",
        ))
        session.commit()

    tenant_holder = {"id": empty_tenant}
    app.dependency_overrides[get_authenticated_principal] = lambda: _principal(
        tenant_holder["id"], "conversation_reader",
    )
    app.dependency_overrides[get_contact_timeline_service] = lambda: ContactTimelineService(
        trusted_business_id=None, uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
    )
    try:
        with TestClient(app) as client:
            tenant_holder["id"] = empty_tenant
            assert client.get(f"/contacts/{contact_id}/conversations").status_code == 404
            assert client.get(f"/contacts/{contact_id}/timeline").status_code == 404
            tenant_holder["id"] = multi_tenant
            assert client.get(f"/contacts/{contact_id}/conversations").status_code == 503
            assert client.get(f"/contacts/{contact_id}/timeline").status_code == 503
            tenant_holder["id"] = default_tenant
            response = client.get(f"/contacts/{contact_id}/conversations")
            assert response.status_code == 200
            assert response.json()["items"] == []
            timeline = client.get(f"/contacts/{contact_id}/timeline")
            assert timeline.status_code == 200
            assert timeline.json()["items"] == []
    finally:
        app.dependency_overrides.clear()


def test_campaign_endpoint_uses_tenant_default_and_rejects_ambiguous_scope(
    business_scope_db, monkeypatch,
):
    engine = business_scope_db
    monkeypatch.setattr("app.routes.workflows.session_factory", lambda: Session(engine))
    ambiguous_tenant, default_tenant = f"tenant-{uuid4()}", f"tenant-{uuid4()}"
    ambiguous_businesses = (f"business-{uuid4()}", f"business-{uuid4()}")
    default_business = f"business-{uuid4()}"
    other_default_tenant_business = f"business-{uuid4()}"
    _add_tenant(engine, tenant_id=ambiguous_tenant, business_ids=ambiguous_businesses)
    _add_tenant(engine, tenant_id=default_tenant,
                business_ids=(default_business, other_default_tenant_business),
                default=default_business)

    tenant_holder = {"id": ambiguous_tenant}
    app.dependency_overrides[get_authenticated_principal] = lambda: _principal(
        tenant_holder["id"], "campaign_reader", "campaign_writer", "workflow_executor",
    )
    app.dependency_overrides[get_campaign_service] = lambda: CampaignService(
        trusted_tenant_id=tenant_holder["id"], trusted_business_id=None,
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
    )
    try:
        with TestClient(app) as client:
            tenant_holder["id"] = ambiguous_tenant
            ambiguous = client.get(f"/campaigns/{uuid4()}")
            assert ambiguous.status_code == 503
            tenant_holder["id"] = default_tenant
            payload = {
                "tenant_id": default_tenant,
                "name": "Default-business regression campaign",
                "channel": "email",
                "audience_filters": {"minimum_priority_score": 65},
                "steps": [{"delay_seconds": 0, "template": {
                    "subject": "Hello {{contact_name}}",
                    "body": "{{business_name}} would like to speak with you.",
                }}],
            }
            created = client.post("/campaigns", json=payload)
            assert created.status_code == 201
            assert created.json()["business_id"] == default_business
            loaded = client.get(f"/campaigns/{created.json()['id']}")
            assert loaded.status_code == 200
            assert loaded.json()["business_id"] == default_business

            # The funnel endpoint has a business_id path segment, but it may
            # not override the authenticated tenant's configured default.
            assert client.get(f"/businesses/{other_default_tenant_business}/funnel").status_code == 404
            funnel = client.get(f"/businesses/{default_business}/funnel")
            assert funnel.status_code == 200
            assert funnel.json()["business_id"] == default_business

            tenant_holder["id"] = ambiguous_tenant
            assert client.get(f"/businesses/{ambiguous_businesses[0]}/funnel").status_code == 503
    finally:
        app.dependency_overrides.clear()
