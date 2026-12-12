"""Characterize ambiguous provider acceptance and retry behavior.

These tests deliberately model a provider that accepts a request but whose
response is lost, and that does not implement request-key deduplication.
They do not assert that Twilio or SendGrid themselves ignore the header.
"""
import json

import pytest

from app.integrations.email.sendgrid import SendGridEmailSender
from app.integrations.provider_support import MappingTenantConfig
from app.integrations.sms.twilio import TwilioDeliveryError, TwilioMessageSender


class Audit:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


class AcceptThenLoseFirstResponse:
    """A provider boundary that commits each POST before returning/raising."""

    def __init__(self, response):
        self.response = response
        self.accepted = []
        self.calls = []

    def request(self, method, url, *, headers, body=None, timeout=10.0):
        self.calls.append((method, url, dict(headers), body, timeout))
        # This fake intentionally does not deduplicate by Idempotency-Key.
        self.accepted.append((method, url, dict(headers), body))
        if len(self.calls) == 1:
            raise TimeoutError("response lost after provider acceptance")
        return self.response


def test_twilio_ambiguous_timeout_can_duplicate_when_provider_does_not_dedupe():
    transport = AcceptThenLoseFirstResponse((201, {"sid": "SM" + "a" * 32}))
    sender = TwilioMessageSender(
        configs=MappingTenantConfig({("tenant-1", "business-1"): {
            "account_sid": "AC123",
            "auth_token": "test-token",
            "from_sms": "+15550000001",
        }}),
        audit_sink=Audit(),
        transport=transport,
    )
    kwargs = {
        "tenant_id": "tenant-1",
        "business_id": "business-1",
        "channel": "sms",
        "recipient": "+15559990001",
        "content": {"body": "Hello"},
        "idempotency_key": "outreach-message-1",
    }

    with pytest.raises(TwilioDeliveryError):
        sender.send(**kwargs)
    sender.send(**kwargs)

    # The adapter preserves the key, but cannot prevent duplicate acceptance
    # when the remote endpoint does not honor that key.
    assert len(transport.accepted) == 2
    assert [call[2]["Idempotency-Key"] for call in transport.calls] == [
        "outreach-message-1",
        "outreach-message-1",
    ]


def test_sendgrid_ambiguous_timeout_can_duplicate_when_provider_does_not_dedupe():
    transport = AcceptThenLoseFirstResponse((202, {"message_id": "sendgrid-message-1"}))
    sender = SendGridEmailSender(
        configs=MappingTenantConfig({("tenant-1", "business-1"): {
            "api_key": "test-token",
            "from_address": "team@example.test",
        }}),
        audit_sink=Audit(),
        transport=transport,
    )
    kwargs = {
        "tenant_id": "tenant-1",
        "business_id": "business-1",
        "channel": "email",
        "recipient": "person@example.test",
        "content": {"subject": "Hello", "body": "Hello"},
        "idempotency_key": "outreach-message-1",
    }

    with pytest.raises(RuntimeError):
        sender.send(**kwargs)
    sender.send(**kwargs)

    assert len(transport.accepted) == 2
    assert [call[2]["Idempotency-Key"] for call in transport.calls] == [
        "outreach-message-1",
        "outreach-message-1",
    ]
    payloads = [json.loads(call[3]) for call in transport.calls]
    assert [
        payload["personalizations"][0]["custom_args"]["idempotency_key"]
        for payload in payloads
    ] == ["outreach-message-1", "outreach-message-1"]
