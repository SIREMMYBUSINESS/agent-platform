"""Opt-in PostgreSQL migration and persisted inbound verification.

Set POSTGRES_TEST_DATABASE_URL to a dedicated database ending in ``_test`` to
run this test. It creates and drops only a temporary schema in that database.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from threading import Barrier
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from psycopg.conninfo import make_conninfo
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, inspect, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.pool import NullPool
from fastapi.testclient import TestClient
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request
import secrets
from sqlmodel import Session, select

from app.persistence.models import (
    Appointment,
    AppointmentSlot,
    Business,
    Campaign,
    ConsentRecord,
    Contact,
    Conversation,
    ConversationAssignment,
    EventLog,
    Lead,
    LeadSource,
    Message,
    QueueTaskRecord,
    OutreachDeliveryAttempt,
    OutreachMessage,
    RoutingRule,
    Service,
    Staff,
    Tenant,
    WorkflowStateRecord,
    WorkspaceStaffMapping,
    VoiceCallCapture,
    VoiceCallTurn,
    VoiceTranscriptionConsent,
    TenantDatabaseAssignment,
    TenantDatabaseAssignmentAudit,
    ControlPlaneApiKey,
    ControlPlaneApiKeyGrant,
    ControlPlaneCredentialCopyAudit,
    WorkspaceUser,
    TenantMembership,
    WorkspaceSession,
)
from app.persistence.unit_of_work import UnitOfWork
from app.services.outreach_execution import OutreachExecutionService
from app.workers.outreach_schema import validate_outreach_recovery_schema
from app.schemas import InboundRequest
from app.services.inbound import InboundService
from app.auth.dependencies import get_authenticated_principal
from app.auth.workspace_roles import workspace_session_digest
from app.queue.contracts import QueueDomain
from app.security import AuthenticatedPrincipal
from app.services.outbound_delivery_service import OutboundDeliveryService
from app.services.voice_call_service import VoiceCallScopeError, VoiceCallService
from app.services.voice_booking_service import VoiceBookingService
from app.main import app


def _bind_alembic_connection_to_current_schema(config: Config, connection) -> None:
    """Keep Alembic's revision ledger inside the disposable test schema."""
    schema_name = connection.execute(
        text("SELECT current_schema()")
    ).scalar_one()
    # The schema lookup autobegins a SQLAlchemy transaction. End it before
    # handing the connection to Alembic, which must own migration transactions
    # so autocommit_block() can safely commit PostgreSQL CONCURRENTLY DDL.
    connection.commit()
    config.attributes["connection"] = connection
    config.attributes["version_table_schema"] = schema_name


@contextmanager
def _temporary_postgres_schema(target_revision: str):
    database_url = os.environ.get("POSTGRES_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("POSTGRES_TEST_DATABASE_URL is not configured")
    parsed = urlsplit(database_url)
    database_name = parsed.path.rstrip("/").split("/")[-1]
    if not parsed.scheme.startswith("postgresql") or not database_name.endswith("_test"):
        pytest.fail("POSTGRES_TEST_DATABASE_URL must target a PostgreSQL database ending in _test")

    schema_name = f"phase1e_{uuid4().hex}"
    admin_engine = create_engine(database_url, poolclass=NullPool)
    admin_connection = admin_engine.connect()
    target_engine = None
    try:
        admin_connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        admin_connection.commit()
        target_engine = create_engine(
            database_url,
            connect_args={"options": f"-c search_path={schema_name},public"},
            poolclass=NullPool,
        )

        # Apply the isolated schema on every DBAPI connection. This is
        # deliberately independent of libpq startup-option parsing so a new
        # SQLModel Session cannot fall back to the shared public schema.
        def set_temporary_search_path(dbapi_connection, _connection_record):
            with dbapi_connection.cursor() as cursor:
                cursor.execute(f'SET search_path TO "{schema_name}", public')
            dbapi_connection.commit()

        event.listen(target_engine, "connect", set_temporary_search_path)

        config_path = Path(__file__).resolve().parents[1] / "alembic.ini"
        with target_engine.connect() as connection:
            current_schema = connection.execute(
                text("SELECT current_schema()")
            ).scalar_one()
            assert current_schema == schema_name, (
                f"connection escaped disposable schema: {current_schema!r}"
            )
            alembic_config = Config(str(config_path))
            _bind_alembic_connection_to_current_schema(alembic_config, connection)
            command.upgrade(alembic_config, target_revision)
            connection.commit()
            actual_revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert actual_revision == target_revision, (
                f"schema stopped at {actual_revision}; expected {target_revision}"
            )
            connection.commit()

        yield target_engine
    finally:
        if target_engine is not None:
            target_engine.dispose()
        admin_connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
        admin_connection.commit()
        admin_connection.close()
        admin_engine.dispose()


@pytest.fixture
def migrated_postgres_schema():
    with _temporary_postgres_schema("0046_redundant_index_cleanup") as engine:
        yield engine


@pytest.fixture
def postgres_schema_at_revision(request):
    with _temporary_postgres_schema(request.param) as engine:
        yield engine


@pytest.fixture
def migrated_control_postgres_schema():
    database_url = os.environ.get("POSTGRES_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("POSTGRES_TEST_DATABASE_URL is not configured")
    parsed = urlsplit(database_url)
    database_name = parsed.path.rstrip("/").split("/")[-1]
    if not parsed.scheme.startswith("postgresql") or not database_name.endswith("_test"):
        pytest.fail("POSTGRES_TEST_DATABASE_URL must target a PostgreSQL database ending in _test")

    schema_name = f"control_auth_{uuid4().hex}"
    admin_engine = create_engine(database_url, poolclass=NullPool)
    admin_connection = admin_engine.connect()
    control_engine = None
    try:
        admin_connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        admin_connection.commit()
        control_engine = create_engine(
            database_url,
            connect_args={"options": f"-csearch_path={schema_name},public"},
            poolclass=NullPool,
        )
        config_path = Path(__file__).resolve().parents[1] / "alembic-control.ini"
        control_config = Config(str(config_path))
        with control_engine.connect() as connection:
            control_config.attributes["connection"] = connection
            command.upgrade(control_config, "head")
            assert "control_plane_api_keys" in inspect(connection).get_table_names()
            assert "control_plane_credential_copy_audits" in inspect(connection).get_table_names()
            assert "tenants" not in inspect(connection).get_table_names()
        yield control_engine
    finally:
        if control_engine is not None:
            control_engine.dispose()
        admin_connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
        admin_connection.commit()
        admin_connection.close()
        admin_engine.dispose()


@pytest.mark.postgres
def test_postgres_concurrent_buffered_slot_reservations_allow_only_one(migrated_postgres_schema):
    """The exclusion constraint serializes overlapping occupied slots at commit."""
    engine = migrated_postgres_schema
    tenant_id = f"booking-tenant-{uuid4()}"
    business_id = f"booking-business-{uuid4()}"
    staff_id = uuid4()
    service_id = uuid4()
    first_slot_id = uuid4()
    second_slot_id = uuid4()
    start = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Booking concurrency tenant"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Booking concurrency business",
            vertical="general", region="US", timezone="UTC",
        ))
        session.flush()
        session.add(Staff(
            id=staff_id, tenant_id=tenant_id, business_id=business_id,
            display_name="Concurrency staff",
        ))
        session.add(Service(
            id=service_id, tenant_id=tenant_id, business_id=business_id,
            name="Consultation", duration_minutes=30,
        ))
        session.flush()
        session.add_all([
            AppointmentSlot(
                id=first_slot_id, tenant_id=tenant_id, business_id=business_id,
                staff_id=staff_id, service_id=service_id,
                starts_at=start, ends_at=start + timedelta(minutes=30),
                buffer_before_minutes=0, buffer_after_minutes=15, status="available",
            ),
            AppointmentSlot(
                id=second_slot_id, tenant_id=tenant_id, business_id=business_id,
                staff_id=staff_id, service_id=service_id,
                starts_at=start + timedelta(minutes=40),
                ends_at=start + timedelta(minutes=70),
                buffer_before_minutes=10, buffer_after_minutes=0, status="available",
            ),
        ])
        session.commit()

    # The appointment bodies do not overlap (09:00â09:30 and 09:40â10:10),
    # but their occupied ranges do overlap once the 15/10 minute buffers apply.
    barrier = Barrier(2)

    def reserve(slot_id):
        with Session(engine) as session:
            barrier.wait(timeout=15)
            try:
                result = session.exec(
                    update(AppointmentSlot)
                    .where(
                        AppointmentSlot.tenant_id == tenant_id,
                        AppointmentSlot.id == slot_id,
                        AppointmentSlot.status == "available",
                    )
                    .values(status="reserved")
                )
                assert result.rowcount == 1
                session.commit()
                return "reserved"
            except IntegrityError:
                session.rollback()
                return "conflict"
            except OperationalError as exc:
                # Concurrent GiST exclusion checks can deadlock while each
                # transaction waits for the other's speculative tuple. PostgreSQL
                # aborts one participant (40P01); treat that losing reservation
                # attempt as a conflict, but only for this SQLSTATE.
                sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
                session.rollback()
                if sqlstate == "40P01":
                    return "conflict"
                raise

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(reserve, (first_slot_id, second_slot_id)))

    assert sorted(outcomes) == ["conflict", "reserved"]
    with Session(engine) as session:
        occupied = session.exec(
            select(AppointmentSlot).where(
                AppointmentSlot.tenant_id == tenant_id,
                AppointmentSlot.status == "reserved",
            )
        ).all()
    assert len(occupied) == 1


@pytest.mark.postgres
def test_postgres_migrations_and_inbound_persistence(migrated_postgres_schema):
    engine = migrated_postgres_schema
    table_names = set(inspect(engine).get_table_names())
    assert {
        "tenants",
        "businesses",
        "contacts",
        "conversations",
        "messages",
        "appointments",
        "workflow_state_records",
        "event_logs",
        "voice_transcription_consents",
        "voice_call_captures",
    } <= table_names
    outreach_columns = {column["name"] for column in inspect(engine).get_columns("outreach_messages")}
    assert {"provider_message_id", "provider_status", "provider_error_code"} <= outreach_columns
    outreach_constraints = inspect(engine).get_unique_constraints("outreach_messages")
    assert any(item["name"] == "uq_outreach_messages_provider_id" for item in outreach_constraints)

    tenant_id = f"tenant-{uuid4()}"
    business_id = f"business-{uuid4()}"
    contact_id = f"contact-{uuid4()}"
    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Integration tenant"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Integration business",
            vertical="general", region="CA",
        ))
        session.flush()
        session.add_all([
            RoutingRule(
                tenant_id=tenant_id, business_id=business_id, weekday=weekday,
                opens_at=time(0, 0), closes_at=time(23, 59),
            )
            for weekday in range(7)
        ])
        session.add(Contact(
            id=contact_id, tenant_id=tenant_id, business_id=business_id,
            full_name="Integration contact",
        ))
        session.flush()
        session.add(ConsentRecord(
            tenant_id=tenant_id, business_id=business_id, contact_id=contact_id,
            channel="email", status="granted", source="trusted_integration_fixture",
        ))
        session.commit()

    service = InboundService(
        trusted_tenant_id=tenant_id,
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
    )
    outcome = service.handle(InboundRequest(
        tenant_id=tenant_id,
        business_id=business_id,
        contact_id=contact_id,
        channel="email",
        text="What are your business hours?",
        contact_name="Integration contact",
        consent_status="granted",
        metadata={"region": "US"},
    ))

    assert outcome["success"] is True
    with Session(engine) as session:
        conversations = session.exec(select(Conversation)).all()
        messages = session.exec(select(Message)).all()
        events = session.exec(select(EventLog)).all()
        workflows = session.exec(select(WorkflowStateRecord)).all()
        persisted_business = session.get(Business, business_id)
        assert session.exec(select(Appointment)).all() == []
        committed_event_count = len(events)
        committed_workflow_count = len(workflows)

    assert len(conversations) == 1
    assert conversations[0].tenant_id == tenant_id
    assert conversations[0].workflow_state == "business_hours_checked"
    assert len(messages) == 2
    assert {event.event_type for event in events} >= {
        "intake.received",
        "business.hours.checked",
    }
    assert persisted_business is not None and persisted_business.region == "CA"
    assert {workflow.state for workflow in workflows} == {
        "intake_received",
        "intent_classified",
        "business_hours_checked",
    }

    class FailingRoutingService:
        def evaluate(self, **_kwargs):
            raise RuntimeError("integration routing failure")

    failing_service = InboundService(
        trusted_tenant_id=tenant_id,
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
        routing_service=FailingRoutingService(),
    )
    with pytest.raises(RuntimeError, match="integration routing failure"):
        failing_service.handle(InboundRequest(
            tenant_id=tenant_id,
            business_id=business_id,
            contact_id=contact_id,
            channel="email",
            text="This transaction must roll back",
            consent_status="granted",
        ))

    with Session(engine) as session:
        assert len(session.exec(select(Conversation)).all()) == 1
        assert len(session.exec(select(Message)).all()) == 2
        assert len(session.exec(select(EventLog)).all()) == committed_event_count
        assert len(session.exec(select(WorkflowStateRecord)).all()) == committed_workflow_count


@pytest.mark.postgres
def test_postgres_composer_rolls_back_flushed_message_and_queue_on_integrity_error(
    migrated_postgres_schema, monkeypatch,
):
    """Exercise the route's duplicate-collision rollback against real PostgreSQL."""
    from app.routes import conversation_sms as sms_route

    engine = migrated_postgres_schema
    now = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
    tenant_id = f"tenant-{uuid4()}"
    business_id = f"business-{uuid4()}"
    contact_id = f"contact-{uuid4()}"
    conversation_id = uuid4()
    workspace_user_id = uuid4()
    staff_id = uuid4()

    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Composer rollback tenant", region="US"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Composer rollback business",
            vertical="general", region="US", country_code="US", timezone="UTC",
        ))
        session.flush()
        session.add(Contact(
            id=contact_id, tenant_id=tenant_id, business_id=business_id,
            phone="+15551234567",
        ))
        session.add(Staff(
            id=staff_id, tenant_id=tenant_id, business_id=business_id,
            display_name="Integration staff",
        ))
        session.flush()
        session.add(Conversation(
            id=conversation_id, tenant_id=tenant_id, business_id=business_id,
            contact_id=contact_id, channel="sms",
        ))
        session.flush()
        session.add_all([
            WorkspaceStaffMapping(
                tenant_id=tenant_id, business_id=business_id,
                workspace_user_id=workspace_user_id, staff_id=staff_id,
            ),
            ConversationAssignment(
                tenant_id=tenant_id, business_id=business_id,
                conversation_id=conversation_id, staff_id=staff_id,
                assigned_by="postgres-integration-test",
            ),
            *[
                RoutingRule(
                    tenant_id=tenant_id, business_id=business_id, weekday=day,
                    opens_at=time(0, 0), closes_at=time(23, 59, 59),
                    after_hours_action="callback", active=True,
                )
                for day in range(7)
            ],
            ConsentRecord(
                tenant_id=tenant_id, business_id=business_id,
                contact_id=contact_id, channel="sms", status="granted", source="test",
            ),
        ])
        session.commit()

    principal = AuthenticatedPrincipal(
        principal_id=f"workspace-user:{workspace_user_id}",
        tenant_id=tenant_id,
        roles=("conversation_writer",),
        auth_source="email_magic_link",
        issued_at=now - timedelta(minutes=1),
    )
    monkeypatch.setattr(sms_route.settings, "environment", "staging")
    monkeypatch.setattr(sms_route.settings, "conversation_sms_composer_enabled", True)
    monkeypatch.setattr(sms_route, "session_factory", lambda: Session(engine))
    monkeypatch.setattr(sms_route, "utcnow", lambda: now)
    app.dependency_overrides[get_authenticated_principal] = lambda: principal

    def stage_then_violate_unique_constraint(
        self, uow, *, tenant, business, contact, conversation, channel, content,
        message_id=None, correlation_id=None, subject=None,
        campaign_step_run_id=None, sent_by_staff_id=None,
    ):
        uow.messages.add(
            tenant_id=tenant.id, conversation_id=conversation.id, sender="agent",
            channel=channel, content=content, direction="outbound",
            delivery_status="pending", message_id=message_id, subject=subject,
            sent_by_staff_id=sent_by_staff_id,
        )
        uow.queue_tasks.enqueue(
            tenant_id=tenant.id, business_id=business.id,
            domain=QueueDomain.OUTREACH.value, task_name="communication.deliver_message",
            idempotency_key=f"message:{message_id}:delivery",
            aggregate_type="message", aggregate_id=str(message_id),
            payload={"message_id": str(message_id)},
            correlation_id=correlation_id or str(message_id),
            traceparent=None, available_at=now, max_attempts=6,
        )
        # First flush proves both intended writes reached PostgreSQL. The second
        # INSERT violates the real messages primary key and aborts the transaction.
        uow.session.flush()
        uow.session.execute(
            text("""
                INSERT INTO messages
                    (id, tenant_id, conversation_id, sender, channel, content,
                     direction, delivery_status)
                VALUES
                    (:id, :tenant_id, :conversation_id, 'agent', 'sms',
                     'duplicate', 'outbound', 'pending')
            """),
            {
                "id": str(message_id),
                "tenant_id": tenant.id,
                "conversation_id": str(conversation.id),
            },
        )
        uow.session.flush()

    monkeypatch.setattr(
        OutboundDeliveryService, "queue", stage_then_violate_unique_constraint,
    )
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post(
                f"/businesses/{business_id}/conversations/{conversation_id}/sms",
                json={"content": "Rollback integration test", "client_key": str(uuid4())},
            )
        assert response.status_code == 409
        assert response.json()["reason_code"] == "idempotency_key_in_progress"

        # Independent sessions ensure no uncommitted/identity-map state masks rows.
        with Session(engine) as session:
            assert session.scalars(
                select(Message).where(Message.tenant_id == tenant_id)
            ).all() == []
            assert session.scalars(
                select(QueueTaskRecord).where(QueueTaskRecord.tenant_id == tenant_id)
            ).all() == []
            assert session.scalars(
                select(EventLog).where(
                    EventLog.tenant_id == tenant_id,
                    EventLog.source == "conversation_sms_composer",
                )
            ).all() == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.postgres
def test_postgres_concurrent_same_call_sid_creates_one_contact_and_lead(migrated_postgres_schema):
    """A unique Call SID anchor serializes parallel call capture retries in PostgreSQL."""
    engine = migrated_postgres_schema
    tenant_id = f"voice-tenant-{uuid4()}"
    business_id = f"voice-business-{uuid4()}"
    call_sid = "CA" + uuid4().hex
    caller_phone = "+15551234567"
    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Voice capture concurrency tenant"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Voice capture business",
            vertical="general", region="US", timezone="UTC",
        ))
        session.commit()

    service = VoiceCallService(uow_factory=lambda: UnitOfWork(lambda: Session(engine)))
    barrier = Barrier(2)

    def capture():
        barrier.wait(timeout=15)
        return service.capture_inbound_call(
            tenant_id=tenant_id, business_id=business_id,
            call_sid=call_sid, caller_phone=caller_phone,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: capture(), range(2)))

    assert results[0].contact_id == results[1].contact_id
    assert results[0].lead_id == results[1].lead_id
    assert sorted([result.idempotent for result in results]) == [False, True]
    with Session(engine) as session:
        assert len(session.exec(select(VoiceCallCapture).where(
            VoiceCallCapture.provider == "twilio", VoiceCallCapture.call_sid == call_sid,
        )).all()) == 1
        assert len(session.exec(select(Contact).where(
            Contact.tenant_id == tenant_id, Contact.business_id == business_id,
            Contact.phone == caller_phone,
        )).all()) == 1
        assert len(session.exec(select(Lead).where(
            Lead.tenant_id == tenant_id, Lead.business_id == business_id,
        )).all()) == 1

    with pytest.raises(VoiceCallScopeError):
        service.capture_inbound_call(
            tenant_id=tenant_id, business_id=business_id,
            call_sid=call_sid, caller_phone="+15557654321",
        )


@pytest.mark.postgres
def test_postgres_transcription_consent_first_write_wins_for_call_sid(migrated_postgres_schema):
    engine = migrated_postgres_schema
    tenant_id = f"consent-tenant-{uuid4()}"
    business_id = f"consent-business-{uuid4()}"
    call_sid = "CA" + uuid4().hex
    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Voice consent tenant"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Voice consent business",
            vertical="general", region="US", timezone="UTC",
        ))
        session.commit()

    service = VoiceCallService(uow_factory=lambda: UnitOfWork(lambda: Session(engine)))
    delivered = datetime.now(UTC)
    first = service.record_transcription_consent(
        tenant_id=tenant_id, business_id=business_id, call_sid=call_sid,
        caller_phone="+15551234567", outcome="accepted",
        disclosure_delivered_at=delivered,
    )
    replay = service.record_transcription_consent(
        tenant_id=tenant_id, business_id=business_id, call_sid=call_sid,
        caller_phone="+15551234567", outcome="accepted",
        disclosure_delivered_at=delivered,
    )
    assert first.transcription_permitted is True
    assert replay == first
    with pytest.raises(VoiceCallScopeError):
        service.record_transcription_consent(
            tenant_id=tenant_id, business_id=business_id, call_sid=call_sid,
            caller_phone="+15551234567", outcome="declined",
            disclosure_delivered_at=delivered,
        )
    with Session(engine) as session:
        rows = session.exec(select(VoiceTranscriptionConsent).where(
            VoiceTranscriptionConsent.call_sid == call_sid,
        )).all()
    assert len(rows) == 1 and rows[0].outcome == "accepted"


@pytest.mark.postgres
def test_postgres_concurrent_same_voice_turn_creates_one_appointment(migrated_postgres_schema):
    """Call-capture row locking and turn uniqueness make parallel booking retries idempotent."""
    engine = migrated_postgres_schema
    tenant_id = f"voice-booking-tenant-{uuid4()}"
    business_id = f"voice-booking-business-{uuid4()}"
    call_sid = "CA" + uuid4().hex
    caller_phone = "+15551230001"
    staff_id, service_id = uuid4(), uuid4()
    now = datetime.now(UTC).replace(microsecond=0)
    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Voice booking tenant"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Voice booking business",
            vertical="general", region="US", timezone="UTC",
        ))
        session.flush()
        session.add_all([
            Staff(id=staff_id, tenant_id=tenant_id, business_id=business_id,
                  display_name="Voice booking staff"),
            Service(id=service_id, tenant_id=tenant_id, business_id=business_id,
                    name="Consultation", duration_minutes=30),
            *[
                RoutingRule(tenant_id=tenant_id, business_id=business_id,
                            weekday=weekday, opens_at=time(0), closes_at=time(23, 59))
                for weekday in range(7)
            ],
        ])
        session.flush()
        session.add_all([
            AppointmentSlot(
                tenant_id=tenant_id, business_id=business_id,
                staff_id=staff_id, service_id=service_id,
                starts_at=datetime.combine((now + timedelta(days=days)).date(), time(10), tzinfo=UTC),
                ends_at=datetime.combine((now + timedelta(days=days)).date(), time(10, 30), tzinfo=UTC),
            ) for days in (3, 4, 5)
        ])
        session.commit()

    call_service = VoiceCallService(uow_factory=lambda: UnitOfWork(lambda: Session(engine)))
    call_service.capture_inbound_call(
        tenant_id=tenant_id, business_id=business_id,
        call_sid=call_sid, caller_phone=caller_phone,
    )
    call_service.record_transcription_consent(
        tenant_id=tenant_id, business_id=business_id,
        call_sid=call_sid, caller_phone=caller_phone, outcome="accepted",
        disclosure_delivered_at=now,
    )
    booking = VoiceBookingService(
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
        digest_secret=b"test-only-voice-turn-digest-secret-32-bytes",
    )
    barrier = Barrier(2)

    def submit():
        barrier.wait(timeout=15)
        return booking.handle_turn(
            tenant_id=tenant_id, business_id=business_id, call_sid=call_sid,
            caller_phone=caller_phone, turn_index=1,
            utterance="I need an appointment for Consultation",
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: submit(), range(2)))
    assert sorted(result.duplicate for result in results) == [False, True]
    assert results[0].appointment_id == results[1].appointment_id
    with Session(engine) as session:
        turns = session.exec(select(VoiceCallTurn).where(
            VoiceCallTurn.provider == "twilio", VoiceCallTurn.call_sid == call_sid,
        )).all()
        appointments = session.exec(select(Appointment).where(
            Appointment.tenant_id == tenant_id, Appointment.business_id == business_id,
        )).all()
        assert len(turns) == 1
        assert len(appointments) == 1
        assert turns[0].appointment_id == appointments[0].id
        assert turns[0].input_digest != "I need an appointment for Consultation"


@pytest.mark.postgres
def test_postgres_tenant_directory_assignment_audit_is_append_only(migrated_postgres_schema):
    engine = migrated_postgres_schema
    tenant_id = f"directory-{uuid4()}"
    audit_id = uuid4()

    with Session(engine) as session:
        session.add(TenantDatabaseAssignment(
            tenant_id=tenant_id, home_region_id="eu-west-1", status="active",
        ))
        session.add(TenantDatabaseAssignmentAudit(
            id=audit_id, tenant_id=tenant_id, action="assignment_provisioned",
            actor_id="ops-automation", new_home_region_id="eu-west-1",
            new_status="active", reason_code="initial_provisioning",
            change_reference="OPS-2026-041",
        ))
        session.commit()

    with Session(engine) as session:
        assert session.get(Tenant, tenant_id) is None
        assert not inspect(engine).get_foreign_keys("tenant_database_assignment_audits")
        row = session.get(TenantDatabaseAssignmentAudit, audit_id)
        row.change_reference = "OPS-2026-042"
        with pytest.raises(DBAPIError, match="append-only"):
            session.commit()
        session.rollback()

    with Session(engine) as session:
        row = session.get(TenantDatabaseAssignmentAudit, audit_id)
        assert row.change_reference == "OPS-2026-041"
        session.delete(row)
        with pytest.raises(DBAPIError, match="append-only"):
            session.commit()
        session.rollback()


@pytest.mark.postgres
def test_postgres_control_plane_auth_tables_are_customer_data_independent(migrated_control_postgres_schema):
    engine = migrated_control_postgres_schema
    tenant_id = f"control-only-{uuid4()}"
    principal_id = f"cp-key-{uuid4()}"
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(TenantDatabaseAssignment(
            tenant_id=tenant_id, home_region_id="us-east-1", status="active",
        ))
        session.add(ControlPlaneApiKey(
            id=principal_id, tenant_id=tenant_id, key_hash=uuid4().hex + uuid4().hex,
            revoked=False, issued_at=now, expires_at=now + timedelta(days=1),
        ))
        session.flush()
        session.add(ControlPlaneApiKeyGrant(
            principal_id=principal_id, tenant_id=tenant_id, roles=["lead_reader"],
            enabled=True, expires_at=now + timedelta(days=1),
        ))
        session.add(ControlPlaneCredentialCopyAudit(
            tenant_id=tenant_id, actor_id="postgres-test-operator", operation="api_key_hash_copy",
            keys_copied=1, grants_copied=1, change_reference="ci-control-auth",
        ))
        session.commit()
    with Session(engine) as session:
        assert "tenants" not in inspect(engine).get_table_names()
        assert session.exec(select(ControlPlaneApiKey).where(
            ControlPlaneApiKey.tenant_id == tenant_id
        )).one().id == principal_id
        assert session.exec(select(ControlPlaneApiKeyGrant).where(
            ControlPlaneApiKeyGrant.tenant_id == tenant_id
        )).one().roles == ["lead_reader"]
        audit = session.exec(select(ControlPlaneCredentialCopyAudit).where(
            ControlPlaneCredentialCopyAudit.tenant_id == tenant_id
        )).one()
        with pytest.raises(DBAPIError):
            session.exec(update(ControlPlaneCredentialCopyAudit).where(
                ControlPlaneCredentialCopyAudit.id == audit.id
            ).values(keys_copied=0))
        session.rollback()
        with pytest.raises(DBAPIError):
            session.exec(text("TRUNCATE control_plane_credential_copy_audits"))
        session.rollback()
        session.add(ControlPlaneApiKeyGrant(
            principal_id="nonexistent-key", tenant_id="nonexistent-tenant",
            roles=["lead_reader"], enabled=True,
        ))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()

def test_postgres_control_api_keys_and_workspace_sessions_use_separate_identity_stores(
    migrated_postgres_schema, migrated_control_postgres_schema, monkeypatch,
):
    """Exercise ap_ and ws_ authentication against two independent PostgreSQL schemas."""
    from app.auth.api_keys import generate_api_key, hash_api_key
    from app.auth.dependencies import _resolve_control_plane_api_key
    import app.auth.dependencies as dependencies
    from app.observability.request_context import current_request_context

    regional_engine = migrated_postgres_schema
    control_engine = migrated_control_postgres_schema
    workspace_digest_key = bytes.fromhex("11" * 32)
    monkeypatch.setattr(
        dependencies.settings, "workspace_session_digest_key", workspace_digest_key.hex(),
    )
    tenant_id = "auth-separation-postgres-tenant"
    now = datetime.now(UTC)
    api_key = generate_api_key()
    workspace_token = "ws_" + secrets.token_urlsafe(32)
    user_id = uuid4()
    membership_id = uuid4()

    with Session(control_engine) as control:
        control.add(TenantDatabaseAssignment(
            tenant_id=tenant_id, home_region_id="us-east-1", status="active",
        ))
        control.add(ControlPlaneApiKey(
            id="control-principal", tenant_id=tenant_id,
            key_hash=hash_api_key(api_key), revoked=False,
            issued_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(days=1),
        ))
        control.flush()
        control.add(ControlPlaneApiKeyGrant(
            principal_id="control-principal", tenant_id=tenant_id,
            roles=["lead_reader"], enabled=True,
        ))
        control.commit()

    with Session(regional_engine) as regional:
        regional.add(Tenant(id=tenant_id, name="Regional workspace tenant"))
        regional.add(WorkspaceUser(
            id=user_id, email="auth-separation@example.test",
            display_name="Regional Workspace User", status="active",
            email_verified_at=now - timedelta(days=1),
        ))
        regional.flush()
        regional.add(TenantMembership(
            id=membership_id, user_id=user_id, tenant_id=tenant_id,
            workspace_label="Regional workspace", role="owner", status="active",
        ))
        regional.flush()
        regional.add(WorkspaceSession(
            user_id=user_id, tenant_id=tenant_id, membership_id=membership_id,
            token_hash=workspace_session_digest(workspace_token, workspace_digest_key),
            issued_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(hours=1),
        ))
        regional.commit()

    regional_sql = []
    event.listen(
        regional_engine, "before_cursor_execute",
        lambda _conn, _cursor, statement, _params, _context, _many: regional_sql.append(statement),
    )
    monkeypatch.setattr(dependencies, "control_session_factory", lambda: Session(control_engine))
    monkeypatch.setattr(dependencies, "session_factory", lambda: Session(regional_engine))
    monkeypatch.setattr(dependencies.settings, "control_plane_api_keys_enabled", True)
    monkeypatch.setattr(dependencies.settings, "tenant_region_routing_enabled", True)
    monkeypatch.setattr(
        dependencies.settings, "control_database_url",
        "postgresql://control.invalid/isolated_control_test",
    )
    monkeypatch.setattr(dependencies.settings, "database_region_id", "us-east-1")
    monkeypatch.setattr(dependencies.settings, "deployment_region_id", "us-east-1")
    monkeypatch.setattr(
        dependencies.RegionService, "assert_runtime_data_access",
        lambda *args, **kwargs: None,
    )

    api_request = Request({
        "type": "http", "method": "GET", "path": "/auth/me", "headers": [],
    })
    context_token = current_request_context.set(None)
    try:
        api_principal = _resolve_control_plane_api_key(api_request, api_key)
    finally:
        current_request_context.reset(context_token)

    api_regional_sql = " ".join(regional_sql).lower()
    assert api_principal.tenant_id == tenant_id
    assert "api_keys" not in api_regional_sql
    assert "api_key_grants" not in api_regional_sql
    assert regional_sql == [], "ap_ authentication must not open the regional database"

    regional_sql.clear()
    workspace_request = Request({
        "type": "http", "method": "GET", "path": "/auth/me", "headers": [],
    })
    context_token = current_request_context.set(None)
    try:
        workspace_principal = get_authenticated_principal(
            request=workspace_request,
            credential=HTTPAuthorizationCredentials(
                scheme="Bearer", credentials=workspace_token,
            ),
            uow_factory=dependencies.get_auth_uow_factory(),
        )
    finally:
        current_request_context.reset(context_token)

    workspace_regional_sql = " ".join(regional_sql).lower()
    assert workspace_principal.tenant_id == tenant_id
    assert workspace_principal.auth_source == "email_magic_link"
    assert "workspace_sessions" in workspace_regional_sql
    assert "workspace_users" in workspace_regional_sql
    assert "tenant_memberships" in workspace_regional_sql
    assert "api_keys" not in workspace_regional_sql
    assert "api_key_grants" not in workspace_regional_sql


@pytest.mark.postgres
def test_postgres_tenant_scoped_lead_business_resolution_and_isolation(migrated_postgres_schema):
    """Each tenant resolves its own business even when the legacy global ID points elsewhere."""
    from app.services.lead_import_service import LeadImportService, LeadProvisioningError

    engine = migrated_postgres_schema
    tenant_a = f"lead-tenant-a-{uuid4()}"
    tenant_b = f"lead-tenant-b-{uuid4()}"
    business_a = f"lead-business-a-{uuid4()}"
    business_b = f"lead-business-b-{uuid4()}"
    lead_a_id, lead_b_id = uuid4(), uuid4()

    with Session(engine) as session:
        for tenant_id, business_id, label, lead_id in (
            (tenant_a, business_a, "A", lead_a_id),
            (tenant_b, business_b, "B", lead_b_id),
        ):
            session.add(Tenant(id=tenant_id, name=f"Lead isolation {label}"))
            session.flush()
            session.add(Business(
                id=business_id, tenant_id=tenant_id, name=f"Lead business {label}",
                vertical="general", region="US", timezone="UTC",
            ))
            session.flush()
            contact_id = f"lead-contact-{label}-{uuid4()}"
            session.add(Contact(
                id=contact_id, tenant_id=tenant_id, business_id=business_id,
                full_name=f"Lead contact {label}",
            ))
            session.flush()
            source = LeadSource(
                tenant_id=tenant_id, business_id=business_id,
                name=f"source-{label}", source_type="manual",
            )
            session.add(source)
            session.flush()
            session.add(Lead(
                id=lead_id, tenant_id=tenant_id, business_id=business_id,
                contact_id=contact_id, source_id=source.id,
            ))
        session.commit()

    def service(tenant_id):
        # Deliberately give both tenants Tenant A's legacy configured business.
        return LeadImportService(
            trusted_tenant_id=tenant_id,
            trusted_business_id=business_a,
            uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
        )

    service_a, service_b = service(tenant_a), service(tenant_b)
    assert [item.lead.id for item in service_a.list()] == [lead_a_id]
    assert [item.lead.id for item in service_b.list()] == [lead_b_id]
    assert service_a.get(lead_id=lead_a_id).lead.business_id == business_a
    assert service_b.get(lead_id=lead_b_id).lead.business_id == business_b

    with pytest.raises(LeadProvisioningError, match="lead not found"):
        service_a.get(lead_id=lead_b_id)
    with pytest.raises(LeadProvisioningError, match="lead not found"):
        service_b.get(lead_id=lead_a_id)

    with Session(engine) as session:
        assert len(session.exec(select(Lead).where(
            Lead.tenant_id.in_([tenant_a, tenant_b])
        )).all()) == 2


@pytest.mark.postgres
def test_postgres_tenant_default_business_composite_fk_and_scope_isolation(migrated_postgres_schema):
    """Each tenant reads its own default; a cross-tenant default is FK-rejected."""
    from app.services.lead_import_service import LeadImportService, LeadProvisioningError

    engine = migrated_postgres_schema
    tenant_a, tenant_b = f"default-tenant-a-{uuid4()}", f"default-tenant-b-{uuid4()}"
    a_default, a_other = f"default-business-a-{uuid4()}", f"default-business-a2-{uuid4()}"
    b_default, b_other = f"default-business-b-{uuid4()}", f"default-business-b2-{uuid4()}"
    lead_a_id, lead_b_id = uuid4(), uuid4()

    with Session(engine) as session:
        session.add_all([
            Tenant(id=tenant_a, name="Default business tenant A"),
            Tenant(id=tenant_b, name="Default business tenant B"),
        ])
        session.flush()
        session.add_all([
            Business(id=a_default, tenant_id=tenant_a, name="A default", vertical="general"),
            Business(id=a_other, tenant_id=tenant_a, name="A other", vertical="general"),
            Business(id=b_default, tenant_id=tenant_b, name="B default", vertical="general"),
            Business(id=b_other, tenant_id=tenant_b, name="B other", vertical="general"),
        ])
        session.flush()
        for tenant_id, business_id, label, lead_id in (
            (tenant_a, a_default, "A", lead_a_id),
            (tenant_b, b_default, "B", lead_b_id),
        ):
            contact_id = f"default-contact-{label}-{uuid4()}"
            session.add(Contact(
                id=contact_id, tenant_id=tenant_id, business_id=business_id,
                full_name=f"Default scope contact {label}",
            ))
            session.flush()
            source = LeadSource(
                tenant_id=tenant_id, business_id=business_id,
                name=f"default-source-{label}", source_type="manual",
            )
            session.add(source)
            session.flush()
            session.add(Lead(
                id=lead_id, tenant_id=tenant_id, business_id=business_id,
                contact_id=contact_id, source_id=source.id,
            ))
        session.commit()

    with Session(engine) as session:
        tenant = session.get(Tenant, tenant_a)
        tenant.default_business_id = b_default
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    with Session(engine) as session:
        session.get(Tenant, tenant_a).default_business_id = a_default
        session.get(Tenant, tenant_b).default_business_id = b_default
        session.commit()

    # Tenant A's legacy value points at another A business; Tenant B's points
    # across tenants. Persisted defaults win in both cases.
    def service(tenant_id: str, legacy_business_id: str) -> LeadImportService:
        return LeadImportService(
            trusted_tenant_id=tenant_id,
            trusted_business_id=legacy_business_id,
            uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
        )

    assert [item.lead.id for item in service(tenant_a, a_other).list()] == [lead_a_id]
    assert [item.lead.id for item in service(tenant_b, a_default).list()] == [lead_b_id]
    with pytest.raises(LeadProvisioningError, match="lead not found"):
        service(tenant_a, a_other).get(lead_id=lead_b_id)
    with pytest.raises(LeadProvisioningError, match="lead not found"):
        service(tenant_b, a_default).get(lead_id=lead_a_id)


@pytest.mark.postgres
def test_postgres_concurrent_twilio_stop_claims_message_before_revocation(
    migrated_postgres_schema, monkeypatch,
):
    """A unique MessageSid claim permits exactly one STOP consent mutation."""
    import threading
    from pathlib import Path

    import app.routes.provider_ingress as ingress
    from app.persistence.models import ProviderWebhookEvent
    from app.persistence.provider_repositories import SQLProviderWebhookRepository

    engine = migrated_postgres_schema
    tenant_id = f"sms-stop-tenant-{uuid4()}"
    business_id = f"sms-stop-business-{uuid4()}"
    contact_id = f"sms-stop-contact-{uuid4()}"
    message_sid = "SM" + uuid4().hex[:32].upper()

    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Concurrent SMS STOP tenant", region="US"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Concurrent SMS STOP business",
            vertical="general", region="US",
        ))
        session.flush()
        session.add(Contact(
            id=contact_id, tenant_id=tenant_id, business_id=business_id,
            phone="+15559990001", full_name="Concurrent STOP contact",
        ))
        session.commit()

    class Resolver:
        def __init__(self, _):
            pass

        def resolve(self, *, tenant_id: str, business_id: str):
            assert tenant_id == self_tenant_id
            assert business_id == self_business_id
            return {
                "account_sid": "AC123", "auth_token": "postgres-test-token",
                "from_sms": "+15550000001",
                "sms_inbound_webhook_url": (
                    "https://example.test/webhooks/sms?"
                    f"tenant_id={self_tenant_id}&business_id={self_business_id}"
                ),
            }

    self_tenant_id, self_business_id = tenant_id, business_id
    monkeypatch.setattr(ingress.settings, "provider_secrets_dir", Path("secrets"))
    monkeypatch.setattr(ingress, "DirectoryTenantConfigResolver", Resolver)
    monkeypatch.setattr(ingress, "validate_twilio_signature", lambda **kwargs: True)
    monkeypatch.setattr(ingress, "require_tenant_home_region", lambda _tenant_id: None)
    monkeypatch.setattr(ingress, "session_factory", lambda: Session(engine))

    # Force both transactions to observe the absent claim before either INSERT.
    barrier = Barrier(2)
    count_lock = threading.Lock()
    observed = {"count": 0}
    original_get = SQLProviderWebhookRepository.get_by_key

    def synchronized_get(self, **kwargs):
        row = original_get(self, **kwargs)
        if kwargs.get("event_key") == message_sid:
            with count_lock:
                wait_for_peer = observed["count"] < 2
                observed["count"] += 1
            if wait_for_peer:
                barrier.wait(timeout=20)
        return row

    monkeypatch.setattr(SQLProviderWebhookRepository, "get_by_key", synchronized_get)
    url = f"/webhooks/sms?tenant_id={tenant_id}&business_id={business_id}"
    payload = {
        "AccountSid": "AC123", "From": "+15559990001", "To": "+15550000001",
        "MessageSid": message_sid, "Body": "STOP",
    }
    headers = {"X-Twilio-Signature": "verified"}

    def post_stop():
        with TestClient(app, raise_server_exceptions=False) as client:
            return client.post(url, data=payload, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _index: post_stop(), range(2)))

    assert sorted(response.status_code for response in responses) == [202, 503]

    # The losing request is retried after the winner commits; it now observes
    # the durable claim and returns an idempotent 202 without a second revoke.
    with TestClient(app, raise_server_exceptions=False) as client:
        retry = client.post(url, data=payload, headers=headers)
    assert retry.status_code == 202
    assert retry.json()["duplicate"] is True

    with Session(engine) as session:
        events = session.exec(
            select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.tenant_id == tenant_id,
                ProviderWebhookEvent.business_id == business_id,
                ProviderWebhookEvent.provider == "twilio",
                ProviderWebhookEvent.event_key == message_sid,
            )
        ).all()
        revocations = session.exec(
            select(ConsentRecord).where(
                ConsentRecord.tenant_id == tenant_id,
                ConsentRecord.business_id == business_id,
                ConsentRecord.contact_id == contact_id,
                ConsentRecord.channel == "sms",
                ConsentRecord.status == "revoked",
            )
        ).all()
    assert len(events) == 1
    assert events[0].event_type == "sms.opt_out"
    assert events[0].status == "processed"
    assert "Body" not in events[0].payload
    assert len(revocations) == 1


@pytest.mark.postgres
def test_public_demo_postgres_session_isolation_and_persistent_turns(migrated_postgres_schema, monkeypatch):
    """Visitor tokens are scoped to one server-created conversation in PostgreSQL."""
    from app.services import public_demo_chat as demo

    engine = migrated_postgres_schema
    monkeypatch.setattr(demo, "session_factory", lambda: Session(engine))
    monkeypatch.setattr(demo.settings, "public_demo_chat_enabled", True)
    monkeypatch.setattr(demo.settings, "environment", "staging")
    monkeypatch.setattr(demo.settings, "public_demo_tenant_id", "fictional-demo-tenant")
    monkeypatch.setattr(demo.settings, "public_demo_business_id", "fictional-demo-business")
    monkeypatch.setattr(demo.settings, "public_demo_allowed_origins", ["https://staging.example.test"])
    monkeypatch.setattr(demo.settings, "workspace_session_digest_key", "ab" * 32)

    first = demo.create_session("https://staging.example.test", "192.0.2.10")
    second = demo.create_session("https://staging.example.test", "192.0.2.11")
    with pytest.raises(demo.PublicDemoDenied):
        demo.send_message(first["conversation_id"], second["visitor_token"],
                          "hello", "https://staging.example.test", "192.0.2.11")

    response = demo.send_message(first["conversation_id"], first["visitor_token"],
                                 "How does the example flow work?",
                                 "https://staging.example.test", "192.0.2.10")
    assert response["reply_source"] == "scripted"
    assert response["turn"] == 1
    with Session(engine) as db:
        rows = db.execute(text("""
            SELECT role, body, reply_source FROM public_demo_messages
            WHERE session_id=:session ORDER BY turn_number, role
        """), {"session": first["conversation_id"]}).mappings().all()
        assert len(rows) == 2
        assert {row["reply_source"] for row in rows} == {"scripted"}
        assert db.execute(text("""
            SELECT count(*) FROM public_demo_messages WHERE session_id=:session
        """), {"session": second["conversation_id"]}).scalar_one() == 0



@pytest.mark.parametrize("postgres_schema_at_revision", ["0042_tenant_default_business"], indirect=True)
@pytest.mark.postgres
def test_postgres_0042_to_0044_outreach_recovery_is_at_most_once(postgres_schema_at_revision):
    """Rehearse the 0043/0044 schema and prove an ambiguous send is never requeued."""
    engine = postgres_schema_at_revision
    config_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    alembic_config = Config(str(config_path))

    # Start at the exact pre-outreach revision in an isolated disposable schema,
    # then exercise only the forward 0043/0044 migration path.
    with engine.connect() as connection:
        _bind_alembic_connection_to_current_schema(alembic_config, connection)
        command.upgrade(alembic_config, "0044_outreach_delivery_leases")
        connection.commit()
        validate_outreach_recovery_schema(connection)
        connection.commit()

    now = datetime.now(UTC)
    tenant_id = f"outreach-recovery-tenant-{uuid4()}"
    business_id = f"outreach-recovery-business-{uuid4()}"
    contact_id = f"outreach-recovery-contact-{uuid4()}"
    campaign_id = uuid4()
    message_id = uuid4()

    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Outreach recovery rehearsal tenant"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Outreach recovery rehearsal",
            vertical="general",
        ))
        session.flush()
        session.add(Contact(
            id=contact_id, tenant_id=tenant_id, business_id=business_id,
            full_name="Synthetic recovery contact", email="recovery@example.test",
        ))
        session.add(Campaign(
            id=campaign_id, tenant_id=tenant_id, business_id=business_id,
            name="Synthetic recovery campaign", channel="email", status="active",
        ))
        session.flush()
        session.add(OutreachMessage(
            id=message_id, tenant_id=tenant_id, business_id=business_id,
            campaign_id=campaign_id, contact_id=contact_id, channel="email",
            idempotency_key=f"recovery-{message_id}", content={"body": "synthetic"},
            content_hash="synthetic-recovery-payload", status="sending", attempts=1,
            provider_call_started_at=now - timedelta(minutes=2),
            delivery_lease_expires_at=now - timedelta(minutes=1),
            scheduled_at=now - timedelta(minutes=3),
        ))
        session.flush()
        session.add(OutreachDeliveryAttempt(
            id=uuid4(), tenant_id=tenant_id, business_id=business_id,
            message_id=message_id, attempt_number=1,
            call_started_at=now - timedelta(minutes=2), outcome="claimed",
            created_at=now - timedelta(minutes=2),
        ))
        session.commit()

    service = OutreachExecutionService(
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
        now_provider=lambda: now,
    )
    assert service.recover_stale_sends(limit=10) == 1

    with Session(engine) as session:
        recovered = session.get(OutreachMessage, message_id)
        attempt = session.exec(
            select(OutreachDeliveryAttempt).where(
                OutreachDeliveryAttempt.message_id == message_id,
                OutreachDeliveryAttempt.attempt_number == 1,
            )
        ).one()
        retry = session.exec(
            select(QueueTaskRecord).where(
                QueueTaskRecord.idempotency_key == f"outreach:{message_id}:attempt:2",
            )
        ).first()

    assert recovered.status == "outcome_unknown"
    assert recovered.delivery_lease_expires_at is None
    assert attempt.outcome == "outcome_unknown"
    assert retry is None, "ambiguous provider outcomes must never be automatically resent"



@pytest.mark.parametrize("postgres_schema_at_revision", ["0042_tenant_default_business"], indirect=True)
@pytest.mark.postgres
def test_postgres_0044_concurrent_expired_lease_recovery_has_one_transition(postgres_schema_at_revision):
    """Two recovery workers race one expired lease; stale completion cannot overwrite recovery."""
    engine = postgres_schema_at_revision
    config_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    config = Config(str(config_path))
    with engine.connect() as connection:
        _bind_alembic_connection_to_current_schema(config, connection)
        command.upgrade(config, "0044_outreach_delivery_leases")
        connection.commit()

    now = datetime.now(UTC)
    tenant_id, business_id = f"lease-race-{uuid4()}", f"lease-business-{uuid4()}"
    contact_id, campaign_id, message_id = f"lease-contact-{uuid4()}", uuid4(), uuid4()
    with Session(engine) as session:
        session.add(Tenant(id=tenant_id, name="Lease race tenant"))
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Lease race business",
            vertical="general",
        ))
        session.flush()
        session.add(Contact(
            id=contact_id, tenant_id=tenant_id, business_id=business_id,
            full_name="Synthetic lease contact", email="lease@example.test",
        ))
        session.add(Campaign(
            id=campaign_id, tenant_id=tenant_id, business_id=business_id,
            name="Synthetic lease campaign", channel="email", status="active",
        ))
        session.flush()
        session.add(OutreachMessage(
            id=message_id, tenant_id=tenant_id, business_id=business_id,
            campaign_id=campaign_id, contact_id=contact_id, channel="email",
            idempotency_key=f"lease-race-{message_id}", content={"body": "synthetic"},
            content_hash="lease-race-payload", status="sending", attempts=1,
            provider_call_started_at=None,
            delivery_lease_expires_at=now - timedelta(minutes=1),
            scheduled_at=now - timedelta(minutes=2),
        ))
        session.flush()
        session.add(OutreachDeliveryAttempt(
            id=uuid4(), tenant_id=tenant_id, business_id=business_id,
            message_id=message_id, attempt_number=1, outcome="claimed",
            call_started_at=None, created_at=now - timedelta(minutes=2),
        ))
        session.commit()

    service = OutreachExecutionService(
        uow_factory=lambda: UnitOfWork(lambda: Session(engine)),
        now_provider=lambda: now,
    )
    barrier = Barrier(2)

    def recover():
        barrier.wait(timeout=15)
        return service.recover_stale_sends(limit=10)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: recover(), range(2)))

    with Session(engine) as session:
        message = session.get(OutreachMessage, message_id)
        attempt = session.exec(select(OutreachDeliveryAttempt).where(
            OutreachDeliveryAttempt.message_id == message_id,
            OutreachDeliveryAttempt.attempt_number == 1,
        )).one()
        retry_tasks = session.exec(select(QueueTaskRecord).where(
            QueueTaskRecord.idempotency_key == f"outreach:{message_id}:attempt:2",
        )).all()

    assert message.status == "scheduled"
    assert message.delivery_lease_expires_at is None
    assert attempt.outcome == "not_started"
    assert len(retry_tasks) == 1, "concurrent recovery must enqueue one idempotent retry"

    # Model a late completion callback from the worker that lost the lease.
    # The repository compare-and-set must reject its stale expected state.
    with pytest.raises(ValueError, match="state changed"):
        with UnitOfWork(lambda: Session(engine)) as uow:
            uow.outreach_messages.set_state(
                tenant_id=tenant_id, business_id=business_id, message_id=message_id,
                expected_status="sending", status="sent", at=now,
                provider_message_id="synthetic-stale-provider-id",
            )
    with Session(engine) as session:
        final = session.get(OutreachMessage, message_id)
    assert final.status == "scheduled"
    assert final.provider_message_id is None


@pytest.mark.parametrize("postgres_schema_at_revision", ["0036_nullable_event_log_conversation"], indirect=True)
@pytest.mark.postgres
def test_postgres_0037_existing_overlap_fails_atomically_then_retry_enforces_half_open_ranges(
    postgres_schema_at_revision,
):
    """A pre-existing conflict blocks 0037; after repair, adjacent ranges pass and overlap is 23P01."""
    engine = postgres_schema_at_revision
    config_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    config = Config(str(config_path))

    tenant_id, business_id = f"overlap-{uuid4()}", f"overlap-business-{uuid4()}"
    staff_id, service_id = uuid4(), uuid4()
    conflict_a, conflict_b = uuid4(), uuid4()
    start = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
    with Session(engine) as session:
        # Use only columns present at revision 0036. The current ORM model also
        # maps fields introduced by later migrations (notably default_business_id).
        session.execute(text("""
            INSERT INTO tenants
                (id, name, region, default_timezone, default_region_id, supported_region_ids)
            VALUES (:id, :name, 'US', 'UTC', 'us-east-1', '[]'::jsonb)
        """), {"id": tenant_id, "name": "Overlap preflight tenant"})
        session.flush()
        session.add(Business(
            id=business_id, tenant_id=tenant_id, name="Overlap preflight business",
            vertical="general", region="US", timezone="UTC",
        ))
        session.flush()
        session.execute(text("""
            INSERT INTO staff (id, tenant_id, business_id, display_name, email, active, created_at)
            VALUES (:id, :tenant, :business, :name, NULL, TRUE, CURRENT_TIMESTAMP)
        """), {
            "id": str(staff_id), "tenant": tenant_id, "business": business_id,
            "name": "Synthetic overlap staff",
        })
        session.add(Service(
            id=service_id, tenant_id=tenant_id, business_id=business_id,
            name="Synthetic service", duration_minutes=30,
        ))
        session.flush()
        session.execute(text("""
            INSERT INTO appointment_slots
                (id, tenant_id, business_id, staff_id, service_id, starts_at, ends_at, status)
            VALUES
                (:a, :tenant, :business, :staff, :service, :start, :end_a, 'reserved'),
                (:b, :tenant, :business, :staff, :service, :start_b, :end_b, 'booked')
        """), {
            "a": str(conflict_a), "b": str(conflict_b), "tenant": tenant_id,
            "business": business_id, "staff": str(staff_id), "service": str(service_id),
            "start": start, "end_a": start + timedelta(hours=1),
            "start_b": start + timedelta(minutes=30),
            "end_b": start + timedelta(hours=1, minutes=30),
        })
        session.commit()

    with engine.connect() as connection:
        failed_config = Config(str(config_path))
        _bind_alembic_connection_to_current_schema(failed_config, connection)
        with pytest.raises(RuntimeError, match="existing reserved/booked slots overlap"):
            command.upgrade(failed_config, "0037_booking_slot_overlap_protection")
        connection.rollback()

    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "0036_nullable_event_log_conversation"
        )
        assert connection.execute(text("""
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'appointment_slots'
              AND column_name IN ('buffer_before_minutes', 'buffer_after_minutes')
        """)).scalar_one() == 0

    with Session(engine) as session:
        session.execute(text("DELETE FROM appointment_slots WHERE id=:id"), {"id": str(conflict_b)})
        session.commit()

    with engine.connect() as connection:
        retry_config = Config(str(config_path))
        _bind_alembic_connection_to_current_schema(retry_config, connection)
        command.upgrade(retry_config, "0037_booking_slot_overlap_protection")
        connection.commit()

    adjacent_start = start + timedelta(hours=3)
    with Session(engine) as session:
        session.execute(text("""
            INSERT INTO appointment_slots
                (id, tenant_id, business_id, staff_id, service_id, starts_at, ends_at, status)
            VALUES
                (:a, :tenant, :business, :staff, :service, :start, :middle, 'booked'),
                (:b, :tenant, :business, :staff, :service, :middle, :end, 'reserved')
        """), {
            "a": str(uuid4()), "b": str(uuid4()), "tenant": tenant_id,
            "business": business_id, "staff": str(staff_id), "service": str(service_id),
            "start": adjacent_start, "middle": adjacent_start + timedelta(hours=1),
            "end": adjacent_start + timedelta(hours=2),
        })
        session.commit()

    with Session(engine) as session:
        with pytest.raises(IntegrityError) as conflict:
            session.execute(text("""
                INSERT INTO appointment_slots
                    (id, tenant_id, business_id, staff_id, service_id, starts_at, ends_at, status)
                VALUES (:id, :tenant, :business, :staff, :service, :start, :end, 'booked')
            """), {
                "id": str(uuid4()), "tenant": tenant_id, "business": business_id,
                "staff": str(staff_id), "service": str(service_id),
                "start": adjacent_start + timedelta(minutes=30),
                "end": adjacent_start + timedelta(hours=1, minutes=30),
            })
        sqlstate = getattr(conflict.value.orig, "sqlstate", None)
        assert sqlstate == "23P01"
        session.rollback()


@pytest.mark.parametrize("postgres_schema_at_revision", ["0045_public_demo_chat"], indirect=True)
@pytest.mark.postgres
def test_postgres_0046_recovers_after_first_concurrent_index_drop(postgres_schema_at_revision):
    """Simulate process loss after the first DROP INDEX CONCURRENTLY and rerun 0046."""
    engine = postgres_schema_at_revision
    config_path = Path(__file__).resolve().parents[1] / "alembic.ini"

    # This is the durable state left by a process interrupted between 0046's
    # two concurrent DROP statements.
    with engine.connect() as connection:
        autocommit = connection.execution_options(isolation_level="AUTOCOMMIT")
        autocommit.exec_driver_sql("DROP INDEX CONCURRENTLY IF EXISTS ix_businesses_tenant_id")

    with engine.connect() as connection:
        retry_config = Config(str(config_path))
        _bind_alembic_connection_to_current_schema(retry_config, connection)
        command.upgrade(retry_config, "0046_redundant_index_cleanup")
        connection.commit()

    with engine.connect() as connection:
        assert connection.execute(text("""
            SELECT
              to_regclass('ix_businesses_tenant_id') IS NULL,
              to_regclass('ix_contact_channel_consents_lookup') IS NULL
        """)).one() == (True, True)
        unique_constraints = set(connection.execute(text("""
            SELECT conname FROM pg_constraint
            WHERE conrelid IN ('businesses'::regclass, 'contact_channel_consents'::regclass)
              AND contype = 'u'
        """)).scalars())
    assert "uq_businesses_tenant_id" in unique_constraints
    assert "uq_contact_channel_consent_scope" in unique_constraints


@pytest.mark.parametrize("postgres_schema_at_revision", ["0029_single_worker_heartbeat"], indirect=True)
@pytest.mark.postgres
def test_postgres_full_chain_revision_failure_stays_at_parent_and_retries(postgres_schema_at_revision):
    """Inject a failure at every alembic_version advance, verify parent, then retry."""
    from alembic.script import ScriptDirectory
    from scripts.benchmark_full_migration_chain import START, TARGETS, _seed_base

    engine = postgres_schema_at_revision
    config_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    with engine.connect() as connection:
        schema_name = connection.execute(text("SELECT current_schema()")).scalar_one()

    # psycopg.make_conninfo expects keyword-style conninfo, not a URI.
    # Convert the PostgreSQL URL first, then add the temporary-schema search path.
    sqlalchemy_url = make_url(os.environ["POSTGRES_TEST_DATABASE_URL"])
    dsn_options = {
        "host": sqlalchemy_url.host,
        "port": sqlalchemy_url.port,
        "dbname": sqlalchemy_url.database,
        "user": sqlalchemy_url.username,
        "password": sqlalchemy_url.password,
    }
    dsn = make_conninfo(
        **{key: value for key, value in dsn_options.items() if value is not None},
        options=f"-c search_path={schema_name},public",
    )
    _seed_base(dsn, 1000)
    script = ScriptDirectory.from_config(Config(str(config_path)))

    for revision in TARGETS:
        revision_obj = script.get_revision(revision)
        parent = revision_obj.down_revision
        assert isinstance(parent, str), f"{revision} must remain a linear migration"

        fired = {"value": False}

        def inject_before_revision_advance(
            connection, cursor, statement, parameters, context, executemany,
        ):
            normalized_statement = " ".join(
                statement.lower().replace('"', "").split()
            )
            version_update = re.search(
                r"\bupdate\s+(?:[a-z_][a-z0-9_]*\.)?alembic_version\b",
                normalized_statement,
            )
            if version_update and not fired["value"]:
                fired["value"] = True
                raise RuntimeError(f"injected version-advance failure: {revision}")

        event.listen(engine, "before_cursor_execute", inject_before_revision_advance)
        try:
            with engine.connect() as connection:
                failed_config = Config(str(config_path))
                _bind_alembic_connection_to_current_schema(failed_config, connection)
                with pytest.raises(RuntimeError, match="injected version-advance failure"):
                    command.upgrade(failed_config, revision)
                connection.rollback()
        finally:
            event.remove(engine, "before_cursor_execute", inject_before_revision_advance)

        assert fired["value"], f"failure hook did not fire for {revision}"
        with engine.connect() as connection:
            current = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert current == parent, f"{revision} failure advanced Alembic to {current}"

        with engine.connect() as connection:
            retry_config = Config(str(config_path))
            _bind_alembic_connection_to_current_schema(retry_config, connection)
            command.upgrade(retry_config, revision)
            connection.commit()
        with engine.connect() as connection:
            current = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert current == revision, f"{revision} retry did not complete"
