"""Gateway-only transcription consent and idempotent inbound call capture."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select
from fastapi.testclient import TestClient

from app.main import app
from app.persistence.models import (
    Appointment, AppointmentSlot, Business, Contact, Lead, Message, RoutingRule,
    Service, Staff, Tenant, VoiceCallCapture, VoiceCallTurn,
    VoiceTranscriptionConsent, WorkflowStateRecord,
)
from app.persistence.unit_of_work import UnitOfWork
from app.services.voice_call_service import VoiceCallScopeError, VoiceCallService

GATEWAY_KEY = "vg_test_" + "q" * 40
CALL_SID = "CA" + "a" * 32
CALLER = "+15552223333"


def gateway_headers(key: str = GATEWAY_KEY):
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def voice_client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([
            Tenant(id="tenant-a", name="Tenant A"),
            Tenant(id="tenant-b", name="Tenant B"),
        ])
        session.flush()
        session.add_all([
            Business(id="business-a", tenant_id="tenant-a", name="Business A", vertical="general"),
            Business(id="business-b", tenant_id="tenant-b", name="Business B", vertical="general"),
            Contact(id="foreign-contact", tenant_id="tenant-b", business_id="business-b", phone=CALLER),
        ])
        session.commit()
    factory = lambda: Session(engine)
    monkeypatch.setattr("app.routes.voice.session_factory", factory)
    monkeypatch.setattr("app.config.settings.voice_gateway_key_sha256", hashlib.sha256(GATEWAY_KEY.encode()).hexdigest())
    try:
        with TestClient(app) as client:
            yield client, engine
    finally:
        engine.dispose()


def consent_payload(**overrides):
    return {
        "tenant_id": "tenant-a",
        "business_id": "business-a",
        "call_sid": CALL_SID,
        "caller_phone": CALLER,
        "outcome": "accepted",
        "disclosure_delivered_at": datetime.now(UTC).isoformat(),
        **overrides,
    }


def capture_payload(**overrides):
    return {
        "tenant_id": "tenant-a", "business_id": "business-a",
        "call_sid": CALL_SID, "caller_phone": CALLER, **overrides,
    }


def test_consent_is_per_call_persisted_and_first_decision_is_immutable(voice_client):
    client, engine = voice_client
    response = client.post("/voice/transcription-consent", headers=gateway_headers(), json=consent_payload())
    assert response.status_code == 201
    assert response.json()["outcome"] == "accepted"
    assert response.json()["transcription_permitted"] is True

    fetched = client.get("/voice/transcription-consent", headers=gateway_headers(), params={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER,
    })
    assert fetched.status_code == 200
    assert fetched.json()["transcription_permitted"] is True
    assert fetched.json()["disclosure_version"] == "voice-transcription-v3"
    assert "stored up to 30 days" in fetched.json()["disclosure_text"]
    assert "esta llamada puede transcribirse" in fetched.json()["disclosure_text"].casefold()
    assert fetched.json()["retention_policy"] == "delete transcript no later than 30 days after the call"
    assert fetched.json()["acknowledged_at"]

    conflict = client.post(
        "/voice/transcription-consent", headers=gateway_headers(),
        json=consent_payload(outcome="declined"),
    )
    assert conflict.status_code == 409
    with Session(engine) as session:
        records = session.exec(select(VoiceTranscriptionConsent)).all()
        assert len(records) == 1
        assert records[0].outcome == "accepted"
        assert records[0].transcription_permitted is True


def test_declined_and_unanswered_are_durable_non_permitting_decisions(voice_client):
    client, engine = voice_client
    for sid, outcome in (("CA" + "b" * 32, "declined"), ("CA" + "c" * 32, "unanswered")):
        response = client.post(
            "/voice/transcription-consent", headers=gateway_headers(),
            json=consent_payload(call_sid=sid, outcome=outcome),
        )
        assert response.status_code == 201
        assert response.json()["transcription_permitted"] is False
    with Session(engine) as session:
        records = session.exec(select(VoiceTranscriptionConsent)).all()
    assert {record.outcome for record in records} == {"declined", "unanswered"}
    assert all(record.transcription_permitted is False for record in records)
    assert all(record.disclosure_text and record.retention_policy for record in records)
    assert next(record for record in records if record.outcome == "declined").acknowledged_at is not None
    assert next(record for record in records if record.outcome == "unanswered").acknowledged_at is None


def test_call_capture_is_idempotent_and_never_matches_contacts_outside_business_scope(voice_client):
    client, engine = voice_client
    first = client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload())
    second = client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload())
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["idempotent"] is False
    assert second.json()["idempotent"] is True
    assert second.json()["contact_id"] == first.json()["contact_id"]
    assert second.json()["lead_id"] == first.json()["lead_id"]
    with Session(engine) as session:
        own_contacts = session.exec(select(Contact).where(
            Contact.tenant_id == "tenant-a", Contact.business_id == "business-a",
            Contact.phone == CALLER,
        )).all()
        leads = session.exec(select(Lead).where(
            Lead.tenant_id == "tenant-a", Lead.business_id == "business-a",
        )).all()
        captures = session.exec(select(VoiceCallCapture)).all()
        assert len(own_contacts) == len(leads) == len(captures) == 1
        assert own_contacts[0].id == first.json()["contact_id"]
        assert captures[0].lead_id is not None
        assert leads[0].contact_id != "foreign-contact"


def test_capture_reuses_an_existing_contact_only_within_the_resolved_business(voice_client):
    client, engine = voice_client
    with Session(engine) as session:
        existing = Contact(
            id="existing-contact-a", tenant_id="tenant-a",
            business_id="business-a", phone=CALLER, full_name="Existing Caller",
        )
        session.add(existing)
        session.commit()

    response = client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload())
    assert response.status_code == 201
    assert response.json()["contact_id"] == "existing-contact-a"
    with Session(engine) as session:
        contacts = session.exec(select(Contact).where(
            Contact.tenant_id == "tenant-a", Contact.business_id == "business-a",
            Contact.phone == CALLER,
        )).all()
        leads = session.exec(select(Lead).where(Lead.tenant_id == "tenant-a")).all()
    assert len(contacts) == 1 and len(leads) == 1
    assert leads[0].contact_id == "existing-contact-a"


def test_same_call_sid_with_conflicting_business_or_caller_is_rejected(voice_client):
    client, _ = voice_client
    created = client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload())
    assert created.status_code == 201
    wrong_scope = client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload(
        tenant_id="tenant-b", business_id="business-b",
    ))
    wrong_caller = client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload(
        caller_phone="+15554445555",
    ))
    assert wrong_scope.status_code == 409
    assert wrong_caller.status_code == 409


def test_gateway_auth_is_required_and_tenant_api_key_is_not_substituted(voice_client):
    client, _ = voice_client
    payload = consent_payload()
    assert client.post("/voice/transcription-consent", json=payload).status_code == 401
    assert client.post("/voice/calls/capture", headers=gateway_headers("tenant-api-key"),
                       json=capture_payload()).status_code == 401
    assert client.post("/voice/calls/turn", json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1, "utterance": "Book a Consultation",
    }).status_code == 401
    assert client.post("/voice/calls/turn", headers=gateway_headers("tenant-api-key"), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1, "utterance": "Book a Consultation",
    }).status_code == 401


def test_call_capture_rolls_back_anchor_contact_lead_and_event_on_failure(voice_client, monkeypatch):
    _, engine = voice_client
    service = VoiceCallService(uow_factory=lambda: UnitOfWork(lambda: Session(engine)))

    def fail_event(*_args, **_kwargs):
        raise RuntimeError("simulated event persistence failure")

    monkeypatch.setattr("app.persistence.lead_repositories.SQLLeadEventRepository.add", fail_event)
    with pytest.raises(RuntimeError, match="simulated event persistence failure"):
        service.capture_inbound_call(
            tenant_id="tenant-a", business_id="business-a",
            call_sid=CALL_SID, caller_phone=CALLER,
        )
    with Session(engine) as session:
        assert session.exec(select(VoiceCallCapture)).all() == []
        assert session.exec(select(Lead).where(Lead.tenant_id == "tenant-a")).all() == []
        assert session.exec(select(Contact).where(Contact.tenant_id == "tenant-a")).all() == []


def test_a_persisted_call_sid_cannot_be_rebound_by_consent_lookup(voice_client):
    client, _ = voice_client
    created = client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload())
    assert created.status_code == 201
    response = client.get("/voice/transcription-consent", headers=gateway_headers(), params={
        "tenant_id": "tenant-b", "business_id": "business-b", "call_sid": CALL_SID,
        "caller_phone": CALLER,
    })
    assert response.status_code == 404



def _seed_voice_booking_schedule(engine, *, multiple_services: bool = False):
    from datetime import time, timedelta
    from uuid import uuid4

    staff_id = uuid4()
    service_id = uuid4()
    now = datetime.now(UTC).replace(microsecond=0)
    with Session(engine) as session:
        session.add(Staff(
            id=staff_id, tenant_id="tenant-a", business_id="business-a",
            display_name="Taylor Voice",
        ))
        session.add(Service(
            id=service_id, tenant_id="tenant-a", business_id="business-a",
            name="Consultation", duration_minutes=30,
        ))
        if multiple_services:
            session.add(Service(
                id=uuid4(), tenant_id="tenant-a", business_id="business-a",
                name="Follow-up", duration_minutes=30,
            ))
        session.add_all([
            RoutingRule(
                tenant_id="tenant-a", business_id="business-a", weekday=weekday,
                opens_at=time(0), closes_at=time(23, 59),
            ) for weekday in range(7)
        ])
        session.flush()
        session.add_all([
            AppointmentSlot(
                tenant_id="tenant-a", business_id="business-a", staff_id=staff_id,
                service_id=service_id,
                starts_at=datetime.combine((now + timedelta(days=days)).date(), time(10), tzinfo=UTC),
                ends_at=datetime.combine((now + timedelta(days=days)).date(), time(10, 30), tzinfo=UTC),
            ) for days in (3, 4, 5)
        ])
        session.commit()


def _prepare_consented_call(client, *, call_sid=CALL_SID, caller=CALLER, outcome="accepted"):
    consent = client.post(
        "/voice/transcription-consent", headers=gateway_headers(),
        json=consent_payload(call_sid=call_sid, caller_phone=caller, outcome=outcome),
    )
    assert consent.status_code == 201, consent.text
    capture = client.post(
        "/voice/calls/capture", headers=gateway_headers(),
        json=capture_payload(call_sid=call_sid, caller_phone=caller),
    )
    assert capture.status_code == 201, capture.text
    return capture.json()


def test_voice_booking_uses_existing_scheduler_and_turn_idempotency_without_persisting_speech(voice_client):
    client, engine = voice_client
    _seed_voice_booking_schedule(engine)
    capture = _prepare_consented_call(client)

    def submit(turn_index: int, utterance: str, **scope):
        payload = {
            "tenant_id": "tenant-a", "business_id": "business-a",
            "call_sid": CALL_SID, "caller_phone": CALLER,
            "turn_index": turn_index, "utterance": utterance, **scope,
        }
        return client.post("/voice/calls/turn", headers=gateway_headers(), json=payload)

    proposed = submit(1, "I need an appointment for Consultation")
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body["handled"] is True
    assert body["intent"] == "appointment"
    assert body["workflow_state"] == "appointment_proposed"
    assert body["appointment_id"]
    assert "Consultation" in body["response_text"]
    assert "https://" not in body["response_text"]
    assert "Reply with" not in body["response_text"]

    duplicate = submit(1, "I need an appointment for Consultation")
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["appointment_id"] == body["appointment_id"]
    conflict = submit(1, "Book a different service")
    assert conflict.status_code == 409

    confirmed = submit(2, "1")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["handled"] is True
    assert confirmed.json()["workflow_state"] == "appointment_confirmed"
    assert confirmed.json()["appointment_id"] == body["appointment_id"]
    assert "confirmed" in confirmed.json()["response_text"].casefold()

    with Session(engine) as session:
        appointments = session.exec(select(Appointment)).all()
        turns = session.exec(select(VoiceCallTurn).order_by(VoiceCallTurn.turn_index)).all()
        messages = session.exec(select(Message)).all()
        states = session.exec(select(WorkflowStateRecord)).all()
        assert len(appointments) == 1 and appointments[0].status == "confirmed"
        assert len(turns) == 2
        assert len(turns[0].input_digest) == 64
        assert turns[0].input_digest != "I need an appointment for Consultation"
        assert "I need an appointment" not in (turns[0].response_text or "")
        assert messages == []
        assert all("utterance" not in state.context for state in states)
        assert all("text" not in state.context for state in states)
        assert turns[0].conversation_id is not None
        assert all(row.conversation_id == turns[0].conversation_id for row in turns)
    assert capture["lead_id"]


def test_voice_booking_requires_persisted_affirmative_consent_and_exact_call_scope(voice_client):
    client, _ = voice_client
    _seed_voice_booking_schedule(voice_client[1])
    # A call can be captured for CRM, but no booking action is available without consent.
    client.post("/voice/calls/capture", headers=gateway_headers(), json=capture_payload())
    denied = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1, "utterance": "Book an appointment for Consultation",
    })
    assert denied.status_code == 409

    declined_sid = "CA" + "b" * 32
    _prepare_consented_call(client, call_sid=declined_sid, outcome="declined")
    declined = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": declined_sid,
        "caller_phone": CALLER, "turn_index": 1, "utterance": "Book an appointment for Consultation",
    })
    assert declined.status_code == 409

    _prepare_consented_call(client, call_sid="CA" + "c" * 32)
    wrong_caller = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": "CA" + "c" * 32,
        "caller_phone": "+15554445555", "turn_index": 1,
        "utterance": "Book an appointment for Consultation",
    })
    assert wrong_caller.status_code == 404


def test_voice_booking_asks_for_service_before_proposing_when_multiple_services_exist(voice_client):
    client, engine = voice_client
    _seed_voice_booking_schedule(engine, multiple_services=True)
    _prepare_consented_call(client)
    first = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1,
        "utterance": "I would like to book an appointment next Tuesday morning",
    })
    assert first.status_code == 200, first.text
    assert first.json()["workflow_state"] == "voice_booking_select_service"
    assert "Consultation" in first.json()["response_text"]
    assert "Follow-up" in first.json()["response_text"]

    second = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 2, "utterance": "Consultation",
    })
    assert second.status_code == 200, second.text
    assert second.json()["workflow_state"] == "appointment_proposed"
    assert second.json()["appointment_id"]
    assert "Consultation" in second.json()["response_text"]



def test_voice_reschedule_request_is_escalated_instead_of_creating_an_extra_booking(voice_client):
    client, engine = voice_client
    _seed_voice_booking_schedule(engine)
    _prepare_consented_call(client)
    response = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1,
        "utterance": "I need to reschedule my appointment",
    })
    assert response.status_code == 200, response.text
    assert response.json()["workflow_state"] == "escalated"
    assert "change or cancel" in response.json()["response_text"]
    with Session(engine) as session:
        assert session.exec(select(Appointment)).all() == []



def test_urgent_voice_turn_takes_priority_over_pending_service_selection(voice_client):
    client, engine = voice_client
    _seed_voice_booking_schedule(engine, multiple_services=True)
    _prepare_consented_call(client)
    first = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1,
        "utterance": "I would like to book an appointment next Tuesday morning",
    })
    assert first.status_code == 200
    assert first.json()["workflow_state"] == "voice_booking_select_service"

    urgent = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 2, "utterance": "I cannot breathe and need emergency help",
    })
    assert urgent.status_code == 200, urgent.text
    assert urgent.json()["workflow_state"] == "escalated"
    assert "emergency services" in urgent.json()["response_text"]
    with Session(engine) as session:
        assert session.exec(select(Appointment)).all() == []


def test_voice_booking_returns_spanish_service_proposal_and_confirmation(voice_client):
    client, engine = voice_client
    _seed_voice_booking_schedule(engine)
    _prepare_consented_call(client)
    proposal = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1,
        "utterance": "Quiero reservar una cita para Consultation el martes por la mañana",
        "language": "es",
    })
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["workflow_state"] == "appointment_proposed"
    assert proposal.json()["response_text"].startswith("Puedo programar su cita")
    assert "Diga el número" in proposal.json()["response_text"]

    confirmation = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 2, "utterance": "uno", "language": "es",
    })
    assert confirmation.status_code == 200, confirmation.text
    assert confirmation.json()["workflow_state"] == "appointment_confirmed"
    assert confirmation.json()["response_text"].startswith("Su cita está confirmada")


def test_voice_booking_selects_service_from_spanish_spoken_ordinal(voice_client):
    client, engine = voice_client
    _seed_voice_booking_schedule(engine, multiple_services=True)
    _prepare_consented_call(client)
    first = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1,
        "utterance": "Quiero reservar una cita el martes por la mañana",
        "language": "es",
    })
    assert first.status_code == 200, first.text
    assert first.json()["workflow_state"] == "voice_booking_select_service"
    assert first.json()["response_text"].startswith("¿Qué servicio")

    second = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 2, "utterance": "primero", "language": "es",
    })
    assert second.status_code == 200, second.text
    assert second.json()["workflow_state"] == "appointment_proposed"
    assert second.json()["response_text"].startswith("Puedo programar su cita")


def test_spanish_voice_booking_reschedule_is_handed_to_staff_without_new_appointment(voice_client):
    client, engine = voice_client
    _seed_voice_booking_schedule(engine)
    _prepare_consented_call(client)
    response = client.post("/voice/calls/turn", headers=gateway_headers(), json={
        "tenant_id": "tenant-a", "business_id": "business-a", "call_sid": CALL_SID,
        "caller_phone": CALLER, "turn_index": 1,
        "utterance": "Necesito reprogramar mi cita",
        "language": "es",
    })
    assert response.status_code == 200, response.text
    assert response.json()["workflow_state"] == "escalated"
    assert "cambiar o cancelar" in response.json()["response_text"]
    with Session(engine) as session:
        assert session.exec(select(Appointment)).all() == []
