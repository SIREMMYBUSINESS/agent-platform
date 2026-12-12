"""SendGrid email adapter with stable message metadata and open/click tracking."""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from email.utils import parseaddr

from app.integrations.provider_support import (
    JSONHTTPTransport, ProviderAuditSink, ProviderConfigurationError,
    DEFAULT_PROVIDER_TIMEOUT_SECONDS, ProviderHTTPError, ProviderRequestError,
    TenantConfigResolver, UrllibJSONTransport, emit_audit,
    parse_retry_after,
)


class SendGridDeliveryError(ProviderRequestError):
    """Sanitized SendGrid request failure with delivery-safety classification."""


class SendGridEmailSender:
    provider_key = "sendgrid"
    endpoint = "https://api.sendgrid.com/v3/mail/send"

    def __init__(self, *, configs: TenantConfigResolver, audit_sink: ProviderAuditSink,
                 transport: JSONHTTPTransport | None = None, timeout: float = DEFAULT_PROVIDER_TIMEOUT_SECONDS):
        self._configs, self._audit = configs, audit_sink
        self._transport, self._timeout = transport or UrllibJSONTransport(), timeout

    def send(self, *, tenant_id: str, business_id: str, channel: str,
             recipient: str, content: Mapping[str, str], idempotency_key: str,
             message_id=None, attempt: int | None = None,
             on_call_start: Callable[[], None] | None = None) -> str | None:
        if channel != "email":
            raise ValueError("SendGridEmailSender only supports email")
        try:
            config = self._configs.resolve(tenant_id=tenant_id, business_id=business_id)
            token, sender = config.get("api_key", "").strip(), config.get("from_address", "").strip()
            if not token or not sender:
                raise ProviderConfigurationError("SendGrid API key and sender are required")
            if parseaddr(recipient)[1] != recipient or "@" not in recipient:
                raise ValueError("valid email address is required")
            if parseaddr(sender)[1] != sender or "@" not in sender:
                raise ProviderConfigurationError("SendGrid sender address is invalid")
            body = content.get("body", "")
            if not body.strip():
                raise ValueError("email body is required")
            payload = {
                "personalizations": [{"to": [{"email": recipient}],
                    "custom_args": {"idempotency_key": idempotency_key,
                                    **({"message_id": str(message_id)} if message_id else {}),
                                    **({"attempt": str(attempt)} if attempt is not None else {})}}],
                "from": {"email": sender},
                "subject": content.get("subject") or "Message from your business",
                "content": [{"type": "text/plain", "value": body}],
                "tracking_settings": {"click_tracking": {"enable": True},
                                       "open_tracking": {"enable": True}},
            }
            request_body = json.dumps(payload, separators=(",", ":")).encode()
            if on_call_start is not None:
                on_call_start()
            status, response = self._transport.request(
                "POST", self.endpoint,
                headers={"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json", "Idempotency-Key": idempotency_key},
                body=request_body, timeout=self._timeout,
            )
            if not 200 <= status < 300:
                response_headers = response.get("provider_response_headers", {})
                raw_retry_after = (response_headers.get("retry-after")
                                   if isinstance(response_headers, Mapping) else None)
                retry_after = parse_retry_after(raw_retry_after)
                raise ProviderHTTPError(status, retry_after_seconds=retry_after)
            response_headers = response.get("provider_response_headers", {})
            provider_id = (response.get("message_id") or response.get("id")
                           or (response_headers.get("x-message-id")
                               if isinstance(response_headers, Mapping) else None))
            emit_audit(self._audit, tenant_id=tenant_id, business_id=business_id,
                       provider=self.provider_key, operation="send_email",
                       idempotency_key=idempotency_key, outcome="succeeded")
            return str(provider_id) if provider_id else None
        except Exception as exc:
            code = (f"provider_http_error:{exc.status_code}" if isinstance(exc, ProviderRequestError)
                    and exc.status_code is not None
                    else exc.error_code if isinstance(exc, ProviderRequestError)
                    else "invalid_email_request" if isinstance(exc, ValueError)
                    else f"sendgrid_error:{type(exc).__name__}")
            emit_audit(self._audit, tenant_id=tenant_id, business_id=business_id,
                       provider=self.provider_key, operation="send_email",
                       idempotency_key=idempotency_key, outcome="failed", error_code=code)
            if isinstance(exc, (ValueError, ProviderConfigurationError)):
                raise
            if isinstance(exc, ProviderRequestError):
                raise SendGridDeliveryError(
                    code, outcome=exc.outcome, status_code=exc.status_code,
                    retry_after_seconds=exc.retry_after_seconds,
                ) from None
            raise SendGridDeliveryError(code, outcome="outcome_unknown") from None


__all__ = ["SendGridDeliveryError", "SendGridEmailSender"]
