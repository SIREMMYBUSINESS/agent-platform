from datetime import UTC, datetime

from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select
from fastapi.testclient import TestClient

from app.integrations.calendar.google import GoogleCalendarProvider
from app.integrations.factory import ProviderAdapterFactory, TenantScopedMessageSender
from app.integrations.provider_support import MappingTenantConfig
from app.integrations.voice.twilio import TwilioVoiceProvider
from app.persistence.models import (
    Business, ConsentRecord, Contact, ProviderWebhookEvent, QueueTaskRecord, Tenant,
)
from app.persistence.unit_of_work import UnitOfWork
from app.security import AuthenticatedPrincipal
from app.services.voice_delivery_service import VoiceDeliveryBlocked, VoiceDeliveryService


class Audit:
    def __init__(self): self.events = []
    def emit(self, event): self.events.append(event)


class Transport:
    def __init__(self, responses=None): self.calls, self.responses = [], list(responses or [])
    def request(self, method, url, *, headers, body=None, timeout=10.0):
        self.calls.append((method, url, dict(headers), body, timeout))
        return self.responses.pop(0) if self.responses else (200, {"items": [], "sid": "CA123"})


def test_google_calendar_availability_uses_tenant_calendar_token_and_bounds():
    transport, audit = Transport(), Audit()
    provider = GoogleCalendarProvider(
        configs=MappingTenantConfig({("t1", "b1"): {
            "access_token": "access-t1", "calendar_id": "cal-1",
        }}), audit_sink=audit, transport=transport,
    )
    result = provider.availability(tenant_id="t1", business_id="b1",
                                   time_min="2026-10-07T09:00:00Z", time_max="2026-10-07T17:00:00Z")
    assert result == []
    assert transport.calls[0][1].startswith("https://www.googleapis.com/calendar/v3/calendars/cal-1/events?")
    assert transport.calls[0][2]["Authorization"] == "Bearer access-t1"


def test_twilio_voice_call_is_tenant_scoped_and_retry_keyed():
    transport = Transport()
    provider = TwilioVoiceProvider(configs=MappingTenantConfig({("t1", "b1"): {
        "account_sid": "AC123", "auth_token": "private", "from_call": "+15550000001",
    }}), audit_sink=Audit(), transport=transport)
    call_sid = provider.initiate_call(tenant_id="t1", business_id="b1",
        recipient="+15559990001", callback_url="https://app.example.test/webhooks/call?tenant_id=t1&business_id=b1",
        idempotency_key="call-1")
    assert call_sid == "CA123"
    assert transport.calls[0][2]["Idempotency-Key"] == "call-1"
    assert "/Accounts/AC123/Calls.json" in transport.calls[0][1]


def test_sendgrid_email_enable_tracking_and_preserve_idempotency_key():
    import json
    from app.integrations.email.sendgrid import SendGridEmailSender
    transport, audit = Transport([(202, {"message_id": "mail-1"})]), Audit()
    provider = SendGridEmailSender(configs=MappingTenantConfig({("t1", "b1"): {
        "api_key": "protected", "from_address": "team@example.test",
    }}), audit_sink=audit, transport=transport)
    result = provider.send(tenant_id="t1", business_id="b1", channel="email",
        recipient="person@example.test", content={"subject": "Hi", "body": "Hello"},
        idempotency_key="message-1")
    payload = json.loads(transport.calls[0][3])
    assert result == "mail-1"
    assert transport.calls[0][2]["Idempotency-Key"] == "message-1"
    assert payload["tracking_settings"]["open_tracking"]["enable"]
    assert payload["tracking_settings"]["click_tracking"]["enable"]


def test_twilio_retry_after_provider_failure_reuses_durable_key():
    import pytest
    from app.integrations.sms.twilio import TwilioMessageSender
    transport, audit = Transport([(503, {}), (201, {"sid": "SM123"})]), Audit()
    sender = TwilioMessageSender(configs=MappingTenantConfig({("t1", "b1"): {
        "account_sid": "AC123", "auth_token": "private", "from_sms": "+15550000001",
    }}), audit_sink=audit, transport=transport)
    kwargs = dict(tenant_id="t1", business_id="b1", channel="sms", recipient="+15559990001",
                  content={"body": "Hello"}, idempotency_key="durable-message-1")
    with pytest.raises(RuntimeError):
        sender.send(**kwargs)
    assert sender.send(**kwargs) == "SM123"
    assert [call[2]["Idempotency-Key"] for call in transport.calls] == [
        "durable-message-1", "durable-message-1",
    ]
    assert [entry.outcome for entry in audit.events] == ["failed", "succeeded"]


def test_adapter_factory_selects_by_scoped_business_configuration():
    config = MappingTenantConfig({
        ("tenant-a", "business-a"): {"sms_provider": "twilio", "account_sid": "AC123",
                                       "auth_token": "private", "from_sms": "+15550000001"},
        ("tenant-b", "business-b"): {"sms_provider": "twilio"},
    })
    factory = ProviderAdapterFactory(configs=config, audit_sink=Audit(), transport=Transport())
    sender = TenantScopedMessageSender(factory)
    sender.send(tenant_id="tenant-a", business_id="business-a", channel="sms",
                recipient="+15550000002", content={"body": "test"}, idempotency_key="message-1")
    assert "Accounts" in factory.transport.calls[0][1]
    try:
        factory.build("sms", tenant_id="tenant-c", business_id="business-c")
    except Exception as exc:
        assert "configuration is unavailable" in str(exc)
    else:
        raise AssertionError("missing scoped provider configuration must fail closed")


def test_provider_webhook_records_are_tenant_scoped_and_idempotent():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda conn, record: conn.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Tenant(id="tenant-webhook", name="Webhook tenant", region="US"))
        session.flush()
        session.add(Business(id="business-webhook", tenant_id="tenant-webhook", name="Webhook business",
                             vertical="general", region="US"))
        session.commit()
    with UnitOfWork(lambda: Session(engine)) as uow:
        first, created = uow.provider_webhooks.record(
            tenant_id="tenant-webhook", business_id="business-webhook", provider="sendgrid",
            event_key="event-1", event_type="email.open",
            payload={"sg_event_id": "event-1", "event": "open"},
            status="processed", result={"accepted": True},
        )
        assert created
        first_id = first.id
    with UnitOfWork(lambda: Session(engine)) as uow:
        repeated, created = uow.provider_webhooks.record(
            tenant_id="tenant-webhook", business_id="business-webhook", provider="sendgrid",
            event_key="event-1", event_type="email.open",
            payload={"sg_event_id": "event-1", "event": "open"},
        )
        assert not created and repeated.id == first_id
    with Session(engine) as session:
        row = session.exec(select(ProviderWebhookEvent)).one()
        assert row.status == "processed" and row.result == {"accepted": True}
    engine.dispose()


def test_inbound_sms_webhook_verifies_then_enqueues_once(monkeypatch):
    import app.routes.provider_ingress as ingress
    from app.main import app

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda conn, record: conn.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Tenant(id="tenant-sms-hook", name="SMS tenant", region="US"))
        session.flush()
        session.add(Business(id="business-sms-hook", tenant_id="tenant-sms-hook", name="SMS business",
                             vertical="general", region="US"))
        session.flush()
        session.add(Contact(id="contact-sms-hook", tenant_id="tenant-sms-hook",
                            business_id="business-sms-hook", phone="+15559990001"))
        session.commit()

    class Resolver:
        def __init__(self, _): pass
        def resolve(self, *, tenant_id, business_id):
            assert tenant_id == "tenant-sms-hook" and business_id == "business-sms-hook"
            return {"account_sid": "AC123", "auth_token": "token",
                    "from_sms": "+15550000001",
                    "sms_inbound_webhook_url": "https://example.test/webhooks/sms?tenant_id=tenant-sms-hook&business_id=business-sms-hook"}

    monkeypatch.setattr(ingress.settings, "provider_secrets_dir", __import__("pathlib").Path("secrets"))
    monkeypatch.setattr(ingress, "DirectoryTenantConfigResolver", Resolver)
    monkeypatch.setattr(ingress, "validate_twilio_signature", lambda **kwargs: True)
    monkeypatch.setattr(ingress, "session_factory", lambda: Session(engine))
    client = TestClient(app)
    url = "/webhooks/sms?tenant_id=tenant-sms-hook&business_id=business-sms-hook"
    payload = {"AccountSid": "AC123", "From": "+15559990001", "To": "+15550000001",
               "MessageSid": "SM" + "a" * 32, "Body": "Hello"}
    first = client.post(url, data=payload, headers={"X-Twilio-Signature": "verified"})
    second = client.post(url, data=payload, headers={"X-Twilio-Signature": "verified"})
    assert first.status_code == second.status_code == 202
    assert first.json()["duplicate"] is False and second.json()["duplicate"] is True
    optout = dict(payload, MessageSid="SM" + "b" * 32, Body="STOP")
    stopped = client.post(url, data=optout, headers={"X-Twilio-Signature": "verified"})
    assert stopped.status_code == 202 and stopped.json()["consent_status"] == "revoked"
    with Session(engine) as session:
        assert session.exec(select(ConsentRecord)).one().status == "revoked"
    engine.dispose()


def test_inbound_email_reply_webhook_matches_contact_queues_once(monkeypatch):
    import app.routes.provider_ingress as ingress
    from app.main import app

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda conn, record: conn.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Tenant(id="tenant-email-hook", name="Email tenant", region="US"))
        session.flush()
        session.add(Business(id="business-email-hook", tenant_id="tenant-email-hook",
                             name="Email business", vertical="general", region="US"))
        session.flush()
        session.add(Contact(id="contact-email-hook", tenant_id="tenant-email-hook",
                            business_id="business-email-hook", email="person@example.test",
                            consent_status="granted"))
        session.commit()

    class Resolver:
        def __init__(self, _): pass
        def resolve(self, *, tenant_id, business_id):
            assert tenant_id == "tenant-email-hook" and business_id == "business-email-hook"
            return {"email_inbound_webhook_secret": "hook-secret",
                    "inbound_email_address": "replies@example.test"}

    monkeypatch.setattr(ingress.settings, "provider_secrets_dir", __import__("pathlib").Path("secrets"))
    monkeypatch.setattr(ingress, "DirectoryTenantConfigResolver", Resolver)
    monkeypatch.setattr(ingress, "_verify_hmac", lambda *args: True)
    monkeypatch.setattr(ingress, "session_factory", lambda: Session(engine))
    client = TestClient(app)
    url = "/webhooks/email/inbound?tenant_id=tenant-email-hook&business_id=business-email-hook"
    payload = {"from": "Jordan <person@example.test>", "to": "replies@example.test",
               "message_id": "email-reply-1", "text": "Yes, Monday morning works"}
    first = client.post(url, json=payload, headers={"X-Provider-Signature": "verified"})
    second = client.post(url, json=payload, headers={"X-Provider-Signature": "verified"})
    assert first.status_code == second.status_code == 202
    assert first.json()["duplicate"] is False and second.json()["duplicate"] is True
    with Session(engine) as session:
        task = session.exec(select(QueueTaskRecord)).one()
    assert task.task_name == "inbound.process"
    assert task.payload["external_message_id"] == "email-reply-1"
    assert task.payload["contact_id"] == "contact-email-hook"
    engine.dispose()


def test_voice_policy_block_happens_before_provider_call():
    import pytest
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda conn, record: conn.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Tenant(id="tenant-call", name="Call tenant", region="US"))
        session.flush()
        session.add(Business(id="business-call", tenant_id="tenant-call", name="Call business",
                             vertical="general", region="US"))
        session.flush()
        session.add(Contact(id="contact-call", tenant_id="tenant-call", business_id="business-call",
                            phone="+15551112222", consent_status="unknown"))
        session.commit()
    class Provider:
        def __init__(self): self.calls = []
        def initiate_call(self, **kwargs): self.calls.append(kwargs); return "CA1"
    provider = Provider()
    service = VoiceDeliveryService(uow_factory=lambda: UnitOfWork(lambda: Session(engine)), provider=provider)
    principal = AuthenticatedPrincipal("writer", "tenant-call", ("campaign_writer",),
                                       "test", datetime.now(UTC))
    with pytest.raises(VoiceDeliveryBlocked, match="consent_unknown"):
        service.initiate(principal, business_id="business-call", contact_id="contact-call",
                         idempotency_key="call-1")
    assert provider.calls == []
    engine.dispose()


def test_twilio_call_start_fence_runs_immediately_before_http_request():
    from app.integrations.sms.twilio import TwilioMessageSender

    order = []

    class OrderedTransport:
        def request(self, method, url, *, headers, body=None, timeout=10.0):
            assert order == ["call_started"]
            order.append("http_request")
            return 201, {"sid": "SM" + "a" * 32}

    sender = TwilioMessageSender(
        configs=MappingTenantConfig({("t1", "b1"): {
            "account_sid": "AC123", "auth_token": "private", "from_sms": "+15550000001",
        }}), audit_sink=Audit(), transport=OrderedTransport(),
    )
    sender.send(
        tenant_id="t1", business_id="b1", channel="sms",
        recipient="+15559990001", content={"body": "Hello"},
        idempotency_key="fenced-twilio", on_call_start=lambda: order.append("call_started"),
    )
    assert order == ["call_started", "http_request"]


def test_sendgrid_call_start_fence_runs_immediately_before_http_request():
    from app.integrations.email.sendgrid import SendGridEmailSender

    order = []

    class OrderedTransport:
        def request(self, method, url, *, headers, body=None, timeout=10.0):
            assert order == ["call_started"]
            order.append("http_request")
            return 202, {"message_id": "sg-message"}

    sender = SendGridEmailSender(
        configs=MappingTenantConfig({("t1", "b1"): {
            "api_key": "protected", "from_address": "team@example.test",
        }}), audit_sink=Audit(), transport=OrderedTransport(),
    )
    sender.send(
        tenant_id="t1", business_id="b1", channel="email",
        recipient="person@example.test", content={"subject": "Hi", "body": "Hello"},
        idempotency_key="fenced-sendgrid", message_id="00000000-0000-0000-0000-000000000001",
        attempt=3, on_call_start=lambda: order.append("call_started"),
    )
    assert order == ["call_started", "http_request"]


def test_twilio_429_exposes_retry_after_and_5xx_is_ambiguous():
    import pytest
    from app.integrations.provider_support import ProviderRequestError
    from app.integrations.sms.twilio import TwilioDeliveryError, TwilioMessageSender

    config = MappingTenantConfig({("t1", "b1"): {
        "account_sid": "AC123", "auth_token": "private", "from_sms": "+15550000001",
    }})
    rate_limited = TwilioMessageSender(
        configs=config, audit_sink=Audit(),
        transport=Transport([(429, {"provider_response_headers": {"retry-after": "90"}})]),
    )
    with pytest.raises(TwilioDeliveryError) as caught:
        rate_limited.send(tenant_id="t1", business_id="b1", channel="sms",
                          recipient="+15559990001", content={"body": "Hello"},
                          idempotency_key="retry-after")
    assert caught.value.outcome == "retryable"
    assert caught.value.status_code == 429
    assert caught.value.retry_after_seconds == 90

    unavailable = TwilioMessageSender(
        configs=config, audit_sink=Audit(), transport=Transport([(503, {})]),
    )
    with pytest.raises(ProviderRequestError) as ambiguous:
        unavailable.send(tenant_id="t1", business_id="b1", channel="sms",
                         recipient="+15559990001", content={"body": "Hello"},
                         idempotency_key="server-error")
    assert ambiguous.value.outcome == "outcome_unknown"
    assert ambiguous.value.status_code == 503


def test_tenant_scoped_sender_forwards_call_start_fence():
    from app.integrations.factory import TenantScopedMessageSender

    order = []

    class Adapter:
        provider_key = "twilio"

        def send(self, **kwargs):
            kwargs["on_call_start"]()
            order.append("provider_send")
            return "SM" + "a" * 32

    class Factory:
        def build(self, kind, *, tenant_id, business_id, region_id=None):
            assert kind == "sms"
            return Adapter()

    sender = TenantScopedMessageSender(Factory())
    result = sender.send(
        tenant_id="tenant", business_id="business", channel="sms",
        recipient="+15550000000", content={"body": "Hi"},
        idempotency_key="factory-fence", on_call_start=lambda: order.append("call_started"),
    )
    assert result == "SM" + "a" * 32
    assert order == ["call_started", "provider_send"]


def test_retry_after_parser_rejects_malformed_and_excessive_values():
    from app.integrations.provider_support import parse_retry_after

    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("not-a-date") is None
    assert parse_retry_after("999999999") is None
    assert parse_retry_after("90") == 90
