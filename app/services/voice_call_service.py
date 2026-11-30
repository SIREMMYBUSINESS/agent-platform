"""Call-scoped transcription consent and idempotent inbound lead capture."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from sqlalchemy.exc import IntegrityError

from app.persistence.models import Business, Tenant, VoiceCallCapture, VoiceTranscriptionConsent
from app.persistence.unit_of_work import UnitOfWork


class VoiceCallScopeError(Exception):
    """A call SID was asserted for a different tenant, business, or caller."""


class VoiceCallProvisioningError(Exception):
    """The tenant or business required for voice capture is not provisioned."""


@dataclass(frozen=True)
class VoiceConsentSnapshot:
    call_sid: str
    outcome: str
    transcription_permitted: bool
    disclosure_version: str
    disclosure_text: str
    purpose: str
    retention_policy: str
    acknowledged_at: datetime | None


@dataclass(frozen=True)
class VoiceCaptureSnapshot:
    call_sid: str
    tenant_id: str
    business_id: str
    contact_id: str
    lead_id: str
    idempotent: bool


def _is_call_sid_unique_violation(exc: IntegrityError, *, constraint_name: str, table: str) -> bool:
    """Identify only the expected idempotency collision; never mask other DB errors."""
    original = exc.orig
    diagnostic = getattr(original, "diag", None)
    reported_name = getattr(diagnostic, "constraint_name", None)
    if reported_name is not None:
        return reported_name == constraint_name
    message = str(original).lower().replace('"', "")
    return constraint_name.lower() in message or (
        f"unique constraint failed: {table}.provider, {table}.call_sid" in message
    )


TRANSCRIPTION_DISCLOSURE_VERSION = "voice-transcription-v3"
TRANSCRIPTION_DISCLOSURE_TEXT = (
    "English: This call may be transcribed live. The transcript is stored up to 30 days, "
    "then deleted. Press 1 to agree or 2 to decline. Without a choice, transcription stays off. "
    "Español: Esta llamada puede transcribirse en vivo. La transcripción se guarda hasta 30 días "
    "y luego se elimina. Presione 1 para aceptar o 2 para rechazar. Sin respuesta, la transcripción "
    "permanece desactivada."
)
TRANSCRIPTION_SUPPORTED_VERSIONS = frozenset({"voice-transcription-v2", TRANSCRIPTION_DISCLOSURE_VERSION})
TRANSCRIPTION_PURPOSE = "bilingual live transcription for receptionist intake and follow-up"
TRANSCRIPTION_RETENTION_POLICY = "delete transcript no later than 30 days after the call"


class VoiceCallService:
    """Persist consent and CRM capture using one tenant-scoped UnitOfWork per operation."""

    def __init__(self, *, uow_factory: Callable[[], UnitOfWork]) -> None:
        self._uow_factory = uow_factory

    @staticmethod
    def _require_scope(uow: UnitOfWork, *, tenant_id: str, business_id: str) -> None:
        tenant: Tenant | None = uow.tenants.get(tenant_id=tenant_id)
        business: Business | None = uow.businesses.get(
            tenant_id=tenant_id, business_id=business_id,
        )
        if tenant is None or business is None:
            raise VoiceCallProvisioningError("voice call scope is not provisioned")

    @staticmethod
    def _matches(row, *, tenant_id: str, business_id: str, caller_phone: str | None) -> bool:
        return (
            row.tenant_id == tenant_id
            and row.business_id == business_id
            and row.caller_phone == caller_phone
        )

    @staticmethod
    def _consent_snapshot(row: VoiceTranscriptionConsent) -> VoiceConsentSnapshot:
        return VoiceConsentSnapshot(
            call_sid=row.call_sid, outcome=row.outcome,
            transcription_permitted=row.transcription_permitted,
            disclosure_version=row.disclosure_version, disclosure_text=row.disclosure_text,
            purpose=row.purpose, retention_policy=row.retention_policy,
            acknowledged_at=row.acknowledged_at,
        )

    def get_transcription_consent(
        self, *, tenant_id: str, business_id: str, call_sid: str,
        caller_phone: str | None,
    ) -> VoiceConsentSnapshot | None:
        with self._uow_factory() as uow:
            self._require_scope(uow, tenant_id=tenant_id, business_id=business_id)
            row = uow.voice_calls.get_consent(provider="twilio", call_sid=call_sid)
            if row is None:
                capture = uow.voice_calls.get_capture(provider="twilio", call_sid=call_sid)
                if capture and not self._matches(
                    capture, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ):
                    raise VoiceCallScopeError("call SID is already bound to another call scope")
                return None
            if not self._matches(
                row, tenant_id=tenant_id, business_id=business_id,
                caller_phone=caller_phone,
            ):
                raise VoiceCallScopeError("call SID is already bound to another call scope")
            return self._consent_snapshot(row)

    def record_transcription_consent(
        self, *, tenant_id: str, business_id: str, call_sid: str,
        caller_phone: str | None, outcome: str, disclosure_delivered_at: datetime,
    ) -> VoiceConsentSnapshot:
        if outcome not in {"accepted", "declined", "unanswered"}:
            raise ValueError("invalid transcription consent outcome")
        if disclosure_delivered_at.tzinfo is None:
            raise ValueError("disclosure timestamp must include a timezone")
        now = datetime.now(UTC)
        try:
            with self._uow_factory() as uow:
                self._require_scope(uow, tenant_id=tenant_id, business_id=business_id)
                capture = uow.voice_calls.get_capture(provider="twilio", call_sid=call_sid)
                if capture and not self._matches(
                    capture, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ):
                    raise VoiceCallScopeError("call SID is already bound to another call scope")
                existing = uow.voice_calls.get_consent(provider="twilio", call_sid=call_sid)
                if existing is not None:
                    if not self._matches(
                        existing, tenant_id=tenant_id, business_id=business_id,
                        caller_phone=caller_phone,
                    ) or existing.outcome != outcome:
                        raise VoiceCallScopeError("call SID already has a different consent decision")
                    return self._consent_snapshot(existing)
                row = uow.voice_calls.add_consent(
                    tenant_id=tenant_id, business_id=business_id, call_sid=call_sid,
                    caller_phone=caller_phone, outcome=outcome,
                    delivered_at=disclosure_delivered_at.astimezone(UTC),
                    acknowledged_at=now if outcome in {"accepted", "declined"} else None,
                    disclosure_version=TRANSCRIPTION_DISCLOSURE_VERSION,
                    disclosure_text=TRANSCRIPTION_DISCLOSURE_TEXT,
                    purpose=TRANSCRIPTION_PURPOSE,
                    retention_policy=TRANSCRIPTION_RETENTION_POLICY,
                )
                return self._consent_snapshot(row)
        except IntegrityError as exc:
            if not _is_call_sid_unique_violation(
                exc, constraint_name="uq_voice_transcription_consent_call",
                table="voice_transcription_consents",
            ):
                raise
            # A concurrent Worker retry may win the unique (provider, Call SID) insert.
            # Re-read in a new transaction and only treat an exact replay as idempotent.
            with self._uow_factory() as uow:
                existing = uow.voice_calls.get_consent(provider="twilio", call_sid=call_sid)
                if existing is None or not self._matches(
                    existing, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ) or existing.outcome != outcome:
                    raise VoiceCallScopeError("call SID already has a different consent decision")
                return self._consent_snapshot(existing)

    def capture_inbound_call(
        self, *, tenant_id: str, business_id: str, call_sid: str, caller_phone: str,
    ) -> VoiceCaptureSnapshot:
        try:
            with self._uow_factory() as uow:
                self._require_scope(uow, tenant_id=tenant_id, business_id=business_id)
                consent = uow.voice_calls.get_consent(provider="twilio", call_sid=call_sid)
                if consent and not self._matches(
                    consent, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ):
                    raise VoiceCallScopeError("call SID is already bound to another call scope")
                existing = uow.voice_calls.get_capture(provider="twilio", call_sid=call_sid)
                if existing is not None:
                    if not self._matches(
                        existing, tenant_id=tenant_id, business_id=business_id,
                        caller_phone=caller_phone,
                    ):
                        raise VoiceCallScopeError("call SID is already bound to another call scope")
                    if not existing.contact_id or not existing.lead_id:
                        raise VoiceCallProvisioningError("inbound call capture is incomplete")
                    return VoiceCaptureSnapshot(
                        call_sid=call_sid, tenant_id=tenant_id, business_id=business_id,
                        contact_id=existing.contact_id, lead_id=str(existing.lead_id),
                        idempotent=True,
                    )

                # The idempotency anchor is inserted first. Its unique constraint serializes
                # competing deliveries before either can create a Contact or Lead.
                capture = uow.voice_calls.add_capture(
                    tenant_id=tenant_id, business_id=business_id,
                    call_sid=call_sid, caller_phone=caller_phone,
                )
                contact = uow.contacts.get_by_destination(
                    tenant_id=tenant_id, business_id=business_id,
                    channel="sms", address=caller_phone,
                )
                if contact is None:
                    contact = uow.contacts.create(
                        tenant_id=tenant_id, business_id=business_id,
                        phone=caller_phone, full_name=None,
                    )
                source = uow.lead_sources.get_or_create(
                    tenant_id=tenant_id, business_id=business_id,
                    name="Inbound phone call", source_type="voice",
                    source_metadata={"provider": "twilio"},
                )
                lead = uow.leads.create(
                    tenant_id=tenant_id, business_id=business_id,
                    contact_id=contact.id, source_id=source.id,
                )
                uow.lead_transitions.record_imported(
                    tenant_id=tenant_id, business_id=business_id, lead_id=lead.id,
                )
                uow.lead_events.add(
                    tenant_id=tenant_id, business_id=business_id,
                    lead_id=lead.id, event_type="lead.captured_from_voice_call",
                    payload={"provider": "twilio", "call_sid": call_sid},
                )
                capture.contact_id = contact.id
                capture.lead_id = lead.id
                uow.session.flush()
                return VoiceCaptureSnapshot(
                    call_sid=call_sid, tenant_id=tenant_id, business_id=business_id,
                    contact_id=contact.id, lead_id=str(lead.id), idempotent=False,
                )
        except IntegrityError as exc:
            if not _is_call_sid_unique_violation(
                exc, constraint_name="uq_voice_call_capture_call",
                table="voice_call_captures",
            ):
                raise
            with self._uow_factory() as uow:
                existing = uow.voice_calls.get_capture(provider="twilio", call_sid=call_sid)
                if existing is None or not self._matches(
                    existing, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ):
                    raise VoiceCallScopeError("call SID already has a different call outcome")
                if not existing.contact_id or not existing.lead_id:
                    raise VoiceCallProvisioningError("inbound call capture is incomplete")
                return VoiceCaptureSnapshot(
                    call_sid=call_sid, tenant_id=tenant_id, business_id=business_id,
                    contact_id=existing.contact_id, lead_id=str(existing.lead_id),
                    idempotent=True,
                )


__all__ = [
    "VoiceCallProvisioningError", "VoiceCallScopeError", "VoiceCallService",
    "VoiceCaptureSnapshot", "VoiceConsentSnapshot",
    "TRANSCRIPTION_DISCLOSURE_VERSION", "TRANSCRIPTION_DISCLOSURE_TEXT",
    "TRANSCRIPTION_PURPOSE", "TRANSCRIPTION_RETENTION_POLICY",
]
