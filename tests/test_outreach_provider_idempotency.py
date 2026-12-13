import json

from app.integrations.email.sendgrid import SendGridEmailSender
from app.integrations.provider_support import MappingTenantConfig


class RecordingAudit:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


class SequenceTransport:
    def __init__(self):
        self.calls = []
        self.responses = [(202, {"message_id": "mail-attempt-1"}),
                          (202, {"message_id": "mail-attempt-2"})]

    def request(self, method, url, *, headers, body=None, timeout=10.0):
        self.calls.append((method, url, dict(headers), body, timeout))
        return self.responses.pop(0)


def test_sendgrid_repeated_attempts_keep_the_same_durable_idempotency_key():
    transport = SequenceTransport()
    audit = RecordingAudit()
    sender = SendGridEmailSender(
        configs=MappingTenantConfig({("tenant-a", "business-a"): {
            "api_key": "test-api-key",
            "from_address": "team@example.test",
        }}),
        audit_sink=audit,
        transport=transport,
    )
    common = {
        "tenant_id": "tenant-a",
        "business_id": "business-a",
        "channel": "email",
        "recipient": "person@example.test",
        "content": {"subject": "Hello", "body": "Test message"},
        "idempotency_key": "outreach-message-123",
        "message_id": "message-123",
    }

    first = sender.send(**common, attempt=1)
    second = sender.send(**common, attempt=2)

    assert first == "mail-attempt-1"
    assert second == "mail-attempt-2"
    assert len(transport.calls) == 2
    assert [call[2]["Idempotency-Key"] for call in transport.calls] == [
        "outreach-message-123",
        "outreach-message-123",
    ]
    payloads = [json.loads(call[3]) for call in transport.calls]
    assert [payload["personalizations"][0]["custom_args"]["idempotency_key"]
            for payload in payloads] == [
        "outreach-message-123",
        "outreach-message-123",
    ]
    assert [payload["personalizations"][0]["custom_args"]["message_id"]
            for payload in payloads] == ["message-123", "message-123"]
    assert [payload["personalizations"][0]["custom_args"]["attempt"]
            for payload in payloads] == ["1", "2"]
    assert [event.idempotency_key for event in audit.events] == [
        "outreach-message-123",
        "outreach-message-123",
    ]
