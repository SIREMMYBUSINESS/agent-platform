from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.auth.dependencies import get_auth_uow_factory, get_authenticated_principal
from app.main import app
from app.persistence.models import (
    Business, BusinessHoliday, EventLog, Staff, StaffTimeOff,
    StaffWeeklySchedule, Tenant, TenantMembership, WorkspaceUser,
)
from app.persistence.unit_of_work import UnitOfWork
from app.security import AuthenticatedPrincipal


@pytest.fixture
def availability_admin_client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    event.listen(
        engine, "connect",
        lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
    )
    SQLModel.metadata.create_all(engine)
    tenant_id, business_id = "availability-tenant", "availability-business"
    other_business_id = "availability-other-business"
    foreign_business_id = "availability-foreign-business"
    owner_id, staff_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add_all([
            Tenant(id=tenant_id, name="Availability tenant", default_timezone="UTC"),
            Tenant(id="availability-foreign-tenant", name="Foreign tenant", default_timezone="UTC"),
        ])
        session.flush()
        session.add_all([
            Business(
                id=business_id, tenant_id=tenant_id, name="Availability business",
                vertical="general", timezone="UTC",
            ),
            Business(
                id=other_business_id, tenant_id=tenant_id, name="Other business",
                vertical="general", timezone="UTC",
            ),
            Business(
                id=foreign_business_id, tenant_id="availability-foreign-tenant",
                name="Foreign business", vertical="general", timezone="UTC",
            ),
        ])
        session.flush()
        session.add(WorkspaceUser(
            id=owner_id, email="owner@availability.test", display_name="Owner",
            status="active", email_verified_at=now,
        ))
        session.flush()
        session.add(TenantMembership(
            id=uuid4(), user_id=owner_id, tenant_id=tenant_id,
            role="owner", status="active",
        ))
        session.add(Staff(
            id=staff_id, tenant_id=tenant_id, business_id=business_id,
            display_name="Taylor", active=True,
        ))
        session.commit()

    factory = lambda: Session(engine, expire_on_commit=False)
    current = {"principal": AuthenticatedPrincipal(
        principal_id=f"workspace-user:{owner_id}",
        tenant_id=tenant_id, roles=("conversation_writer",),
        auth_source="email_magic_link", issued_at=now,
    )}

    def set_principal(*, role="owner", auth_source="email_magic_link", permissions=()):
        with Session(engine) as session:
            membership = session.exec(select(TenantMembership).where(
                TenantMembership.user_id == owner_id,
                TenantMembership.tenant_id == tenant_id,
            )).one()
            membership.role = role
            session.commit()
        current["principal"] = AuthenticatedPrincipal(
            principal_id=(
                f"workspace-user:{owner_id}" if auth_source == "email_magic_link"
                else str(uuid4())
            ),
            tenant_id=tenant_id, roles=tuple(permissions) or ("conversation_writer",),
            auth_source=auth_source, issued_at=datetime.now(UTC),
        )

    app.dependency_overrides[get_authenticated_principal] = lambda: current["principal"]
    app.dependency_overrides[get_auth_uow_factory] = lambda: (lambda: UnitOfWork(factory))
    monkeypatch.setattr("app.routes.staff_availability.session_factory", factory)
    try:
        with TestClient(app) as client:
            yield {
                "client": client, "engine": engine, "factory": factory,
                "tenant_id": tenant_id, "business_id": business_id,
                "other_business_id": other_business_id, "foreign_business_id": foreign_business_id,
                "staff_id": staff_id,
                "owner_id": owner_id, "set_principal": set_principal,
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_owner_can_read_and_replace_staff_weekly_schedule(availability_admin_client):
    ctx = availability_admin_client
    client, staff_id, business_id = ctx["client"], ctx["staff_id"], ctx["business_id"]
    listed = client.get(f"/businesses/{business_id}/staff-availability")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["schedule_mode"] == "inherit_business_hours"
    assert listed.json()["items"][0]["weekly_schedule"] == []

    updated = client.put(
        f"/businesses/{business_id}/staff/{staff_id}/availability",
        json={
            "schedule_mode": "custom",
            "weekly_schedule": [
                {"weekday": 0, "opens_at": "09:00", "closes_at": "17:00"},
                {"weekday": 2, "opens_at": "10:00", "closes_at": "14:00"},
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    result = updated.json()
    assert result["schedule_mode"] == "custom"
    assert [row["weekday"] for row in result["weekly_schedule"]] == [0, 2]

    with Session(ctx["engine"]) as session:
        staff = session.get(Staff, staff_id)
        rows = session.exec(select(StaffWeeklySchedule).where(
            StaffWeeklySchedule.staff_id == staff_id,
            StaffWeeklySchedule.active.is_(True),
        )).all()
    assert staff.schedule_mode == "custom"
    assert len(rows) == 2

    inherited = client.put(
        f"/businesses/{business_id}/staff/{staff_id}/availability",
        json={"schedule_mode": "inherit_business_hours", "weekly_schedule": []},
    )
    assert inherited.status_code == 200
    assert inherited.json()["weekly_schedule"] == []
    with Session(ctx["engine"]) as session:
        rows = session.exec(select(StaffWeeklySchedule).where(
            StaffWeeklySchedule.staff_id == staff_id,
        )).all()
    assert len(rows) == 2
    assert all(row.active is False for row in rows)


def test_duplicate_weekday_or_equal_times_are_rejected(availability_admin_client):
    ctx = availability_admin_client
    url = f"/businesses/{ctx['business_id']}/staff/{ctx['staff_id']}/availability"
    duplicate = ctx["client"].put(url, json={
        "schedule_mode": "custom",
        "weekly_schedule": [
            {"weekday": 1, "opens_at": "09:00", "closes_at": "17:00"},
            {"weekday": 1, "opens_at": "10:00", "closes_at": "18:00"},
        ],
    })
    assert duplicate.status_code == 422
    equal = ctx["client"].put(url, json={
        "schedule_mode": "custom",
        "weekly_schedule": [
            {"weekday": 1, "opens_at": "09:00", "closes_at": "09:00"},
        ],
    })
    assert equal.status_code == 422


def test_time_off_requires_timezone_and_is_normalized_to_utc(availability_admin_client):
    ctx = availability_admin_client
    url = f"/businesses/{ctx['business_id']}/staff/{ctx['staff_id']}/time-off"
    naive = ctx["client"].post(url, json={
        "starts_at": "2026-12-02T09:00:00",
        "ends_at": "2026-12-02T10:00:00",
    })
    assert naive.status_code == 422

    created = ctx["client"].post(url, json={
        "starts_at": "2026-12-02T09:00:00+02:00",
        "ends_at": "2026-12-02T10:30:00+02:00",
        "reason": "Annual leave",
    })
    assert created.status_code == 201, created.text
    data = created.json()
    assert data["starts_at"] == "2026-12-02T07:00:00Z"
    assert data["ends_at"] == "2026-12-02T08:30:00Z"

    listed = ctx["client"].get(url)
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    record_id = data["id"]
    removed = ctx["client"].delete(f"{url}/{record_id}")
    assert removed.status_code == 204
    assert ctx["client"].get(url).json()["items"] == []
    with Session(ctx["engine"]) as session:
        persisted = session.get(StaffTimeOff, UUID(record_id))
    assert persisted.active is False


def test_time_off_end_must_be_after_start(availability_admin_client):
    ctx = availability_admin_client
    response = ctx["client"].post(
        f"/businesses/{ctx['business_id']}/staff/{ctx['staff_id']}/time-off",
        json={
            "starts_at": "2026-12-02T10:00:00Z",
            "ends_at": "2026-12-02T09:00:00Z",
        },
    )
    assert response.status_code == 422


def test_business_holidays_can_be_created_removed_and_reactivated(availability_admin_client):
    ctx = availability_admin_client
    url = f"/businesses/{ctx['business_id']}/holidays"
    created = ctx["client"].post(url, json={
        "holiday_date": "2026-12-25", "name": "Christmas",
    })
    assert created.status_code == 201, created.text
    holiday_id = created.json()["id"]

    duplicate = ctx["client"].post(url, json={
        "holiday_date": "2026-12-25", "name": "Duplicate",
    })
    assert duplicate.status_code == 409
    assert len(ctx["client"].get(url).json()["items"]) == 1

    removed = ctx["client"].delete(f"{url}/{holiday_id}")
    assert removed.status_code == 204
    assert ctx["client"].get(url).json()["items"] == []

    restored = ctx["client"].post(url, json={
        "holiday_date": "2026-12-25", "name": "Holiday restored",
    })
    assert restored.status_code == 201, restored.text
    assert restored.json()["id"] == holiday_id
    assert restored.json()["name"] == "Holiday restored"

    with Session(ctx["engine"]) as session:
        holidays = session.exec(select(BusinessHoliday)).all()
        events = session.exec(select(EventLog).where(
            EventLog.event_type.like("business.holiday.%"),
        )).all()
    assert len(holidays) == 1 and holidays[0].active is True
    assert len(events) == 3


def test_owner_admin_role_and_business_tenant_scope_are_enforced(availability_admin_client):
    ctx = availability_admin_client
    client, business_id, other_business_id = (
        ctx["client"], ctx["business_id"], ctx["other_business_id"],
    )
    ctx["set_principal"](role="manager")
    assert client.get(f"/businesses/{business_id}/staff-availability").status_code == 403

    ctx["set_principal"](role="owner", auth_source="api_key")
    assert client.get(f"/businesses/{business_id}/staff-availability").status_code == 403

    ctx["set_principal"](role="owner", auth_source="api_key", permissions=("staff_availability_admin",))
    allowed = client.get(f"/businesses/{business_id}/staff-availability")
    assert allowed.status_code == 200
    saved = client.put(
        f"/businesses/{business_id}/staff/{ctx['staff_id']}/availability",
        json={"schedule_mode": "custom", "weekly_schedule": []},
    )
    assert saved.status_code == 200, saved.text
    assert client.get(f"/businesses/{ctx['foreign_business_id']}/staff-availability").status_code == 404
    with Session(ctx["engine"]) as session:
        event = session.exec(select(EventLog).where(EventLog.event_type == "staff.availability.updated")).one()
    assert event.payload["actor_type"] == "api_key"
    assert "actor_api_key_id" in event.payload
    assert "actor_workspace_user_id" not in event.payload

    ctx["set_principal"](role="owner")
    assert client.get(f"/businesses/{other_business_id}/staff-availability").status_code == 200
    missing = client.put(
        f"/businesses/{other_business_id}/staff/{ctx['staff_id']}/availability",
        json={"schedule_mode": "custom", "weekly_schedule": []},
    )
    assert missing.status_code == 404


def test_owner_can_list_only_businesses_in_current_tenant(availability_admin_client):
    ctx = availability_admin_client
    response = ctx["client"].get("/staff-availability/businesses")
    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["id"] for item in items} == {
        ctx["business_id"], ctx["other_business_id"],
    }
    assert all(item["timezone"] == "UTC" for item in items)

