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
    Business, Contact, Lead, Tenant, VoiceCallCapture, VoiceTranscriptionConsent,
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
    assert fetched.json()["disclosure_version"] == "voice-transcription-v2"
    assert "stored for up to 30 days" in fetched.json()["disclosure_text"]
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
