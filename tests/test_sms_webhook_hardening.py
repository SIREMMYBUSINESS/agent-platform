"""Inbound Twilio SMS edge-case coverage with durable event assertions."""

from pathlib import Path
import hashlib
import hmac

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from app.persistence.models import (
    Business, ConsentRecord, Contact, ProviderWebhookEvent, Tenant,
)


def _sms_client(monkeypatch, *, contact_phone=None):
    import app.routes.provider_ingress as ingress
    from app.main import app

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=__import__("sqlalchemy.pool", fromlist=["StaticPool"]).StaticPool,
    )
    event.listen(engine, "connect", lambda conn, record: conn.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Tenant(id="sms-edge-tenant", name="SMS edge tenant", region="US"))
        session.flush()
        session.add(Business(
            id="sms-edge-business", tenant_id="sms-edge-tenant",
            name="SMS edge business", vertical="general", region="US",
        ))
        session.flush()
        if contact_phone is not None:
            session.add(Contact(
                id="sms-edge-contact", tenant_id="sms-edge-tenant",
                business_id="sms-edge-business", phone=contact_phone,
                full_name="SMS edge contact",
            ))
        session.commit()

    class Resolver:
        def __init__(self, _):
            pass

        def resolve(self, *, tenant_id, business_id):
            assert tenant_id == "sms-edge-tenant"
            assert business_id == "sms-edge-business"
            return {
                "account_sid": "AC123", "auth_token": "test-token",
                "from_sms": "+15550000001",
                "sms_inbound_webhook_url": (
                    "https://example.test/webhooks/sms?"
                    "tenant_id=sms-edge-tenant&business_id=sms-edge-business"
                ),
            }

    monkeypatch.setattr(ingress.settings, "provider_secrets_dir", Path("secrets"))
    monkeypatch.setattr(ingress, "DirectoryTenantConfigResolver", Resolver)
    monkeypatch.setattr(ingress, "validate_twilio_signature", lambda **kwargs: True)
    monkeypatch.setattr(ingress, "require_tenant_home_region", lambda tenant_id: None)
    monkeypatch.setattr(ingress, "session_factory", lambda: Session(engine))
    return TestClient(app), engine


def _payload(*, message_sid="SM" + "c" * 32, sender="+15559990001",
             recipient="+15550000001", body="Hello"):
    return {
        "AccountSid": "AC123", "From": sender, "To": recipient,
        "MessageSid": message_sid, "Body": body,
    }


def test_unknown_sms_sender_is_recorded_without_raw_number_or_message_body(monkeypatch):
    import app.routes.provider_ingress as ingress

    client, engine = _sms_client(monkeypatch)
    test_hmac_key = "test-only-sms-hmac-key-material-with-at-least-32-bytes"
    monkeypatch.setattr(ingress.settings, "sms_unmatched_sender_persistence_enabled", True)
    monkeypatch.setattr(ingress.settings, "sms_unmatched_sender_hmac_key", test_hmac_key)
    try:
        url = "/webhooks/sms?tenant_id=sms-edge-tenant&business_id=sms-edge-business"
        payload = _payload(body="Please call me about my account")
        response = client.post(
            url, data=payload, headers={"X-Twilio-Signature": "verified"},
        )
        repeated = client.post(
            url, data=payload, headers={"X-Twilio-Signature": "verified"},
        )
        assert response.status_code == repeated.status_code == 202
        assert response.json()["status"] == "unmatched_sender"
        assert response.json()["duplicate"] is False
        assert repeated.json()["duplicate"] is True
        with Session(engine) as session:
            row = session.exec(select(ProviderWebhookEvent)).one()
            assert row.event_type == "sms.unmatched_sender"
            expected_digest = hmac.new(
                test_hmac_key.encode("utf-8"), b"+15559990001", hashlib.sha256,
            ).hexdigest()
            assert row.payload == {
                "MessageSid": "SM" + "c" * 32,
                "from_hmac_sha256": expected_digest,
                "body_length": len("Please call me about my account"),
            }
            assert "From" not in row.payload
            assert "Body" not in row.payload
            assert "+15559990001" not in repr(row.payload)
            assert row.status == "ignored"
    finally:
        client.close()
        engine.dispose()



def test_unknown_sms_sender_persistence_is_disabled_by_default(monkeypatch):
    import app.routes.provider_ingress as ingress

    client, engine = _sms_client(monkeypatch)
    monkeypatch.setattr(ingress.settings, "sms_unmatched_sender_persistence_enabled", False)
    try:
        url = "/webhooks/sms?tenant_id=sms-edge-tenant&business_id=sms-edge-business"
        response = client.post(
            url, data=_payload(sender="+15559990001"),
            headers={"X-Twilio-Signature": "verified"},
        )
        assert response.status_code == 202
        assert response.json() == {
            "accepted": True, "duplicate": False, "persisted": False,
            "status": "unmatched_sender",
        }
        with Session(engine) as session:
            assert session.exec(select(ProviderWebhookEvent)).all() == []
    finally:
        client.close()
        engine.dispose()


def test_unknown_sms_sender_persistence_fails_closed_without_hmac_key(monkeypatch):
    import app.routes.provider_ingress as ingress

    client, engine = _sms_client(monkeypatch)
    monkeypatch.setattr(ingress.settings, "sms_unmatched_sender_persistence_enabled", True)
    monkeypatch.setattr(ingress.settings, "sms_unmatched_sender_hmac_key", None)
    try:
        url = "/webhooks/sms?tenant_id=sms-edge-tenant&business_id=sms-edge-business"
        response = client.post(
            url, data=_payload(sender="+15559990001"),
            headers={"X-Twilio-Signature": "verified"},
        )
        assert response.status_code == 503
        with Session(engine) as session:
            assert session.exec(select(ProviderWebhookEvent)).all() == []
    finally:
        client.close()
        engine.dispose()

def test_wrong_sms_destination_creates_sanitized_operator_event(monkeypatch):
    client, engine = _sms_client(monkeypatch)
    try:
        url = "/webhooks/sms?tenant_id=sms-edge-tenant&business_id=sms-edge-business"
        response = client.post(
            url, data=_payload(recipient="+15558887777", body="Private content"),
            headers={"X-Twilio-Signature": "verified"},
        )
        assert response.status_code == 403
        with Session(engine) as session:
            row = session.exec(select(ProviderWebhookEvent)).one()
            assert row.event_type == "sms.destination_mismatch"
            assert row.payload == {
                "MessageSid": "SM" + "c" * 32,
                "body_length": len("Private content"),
            }
            assert row.result == {"reason_code": "destination_not_configured"}
            assert row.status == "ignored"
    finally:
        client.close()
        engine.dispose()


def test_stop_event_is_claimed_before_consent_revocation(monkeypatch):
    import app.routes.provider_ingress as ingress

    client, engine = _sms_client(monkeypatch, contact_phone="+15559990001")
    original_apply = ingress.OptOutService.apply_contact
    try:
        def assert_claimed_first(self, uow, **kwargs):
            claimed = uow.provider_webhooks.get_by_key(
                tenant_id="sms-edge-tenant", business_id="sms-edge-business",
                provider="twilio", event_key="SM" + "c" * 32,
            )
            assert claimed is not None and claimed.status == "received"
            return original_apply(self, uow, **kwargs)

        monkeypatch.setattr(ingress.OptOutService, "apply_contact", assert_claimed_first)
        url = "/webhooks/sms?tenant_id=sms-edge-tenant&business_id=sms-edge-business"
        response = client.post(
            url, data=_payload(body="STOP"),
            headers={"X-Twilio-Signature": "verified"},
        )
        assert response.status_code == 202
        with Session(engine) as session:
            event_row = session.exec(select(ProviderWebhookEvent)).one()
            revocations = session.exec(
                select(ConsentRecord).where(ConsentRecord.status == "revoked")
            ).all()
            assert event_row.event_type == "sms.opt_out"
            assert event_row.status == "processed"
            assert len(revocations) == 1
    finally:
        client.close()
        engine.dispose()


def test_start_does_not_restore_sms_consent(monkeypatch):
    client, engine = _sms_client(monkeypatch, contact_phone="+15559990001")
    try:
        with Session(engine) as session:
            session.add(ConsentRecord(
                tenant_id="sms-edge-tenant", business_id="sms-edge-business",
                contact_id="sms-edge-contact", channel="sms",
                status="revoked", source="prior_stop",
            ))
            session.commit()
        url = "/webhooks/sms?tenant_id=sms-edge-tenant&business_id=sms-edge-business"
        response = client.post(
            url, data=_payload(body="START"),
            headers={"X-Twilio-Signature": "verified"},
        )
        assert response.status_code == 202
        with Session(engine) as session:
            records = session.exec(
                select(ConsentRecord).where(
                    ConsentRecord.tenant_id == "sms-edge-tenant",
                    ConsentRecord.business_id == "sms-edge-business",
                    ConsentRecord.contact_id == "sms-edge-contact",
                    ConsentRecord.channel == "sms",
                )
            ).all()
            assert [record.status for record in records] == ["revoked"]
    finally:
        client.close()
        engine.dispose()
