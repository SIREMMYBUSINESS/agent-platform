"""Tenant-scoped persistence for inbound voice consent and Call SID correlation."""
from __future__ import annotations

from datetime import datetime
from sqlmodel import Session, select

from app.persistence.models import VoiceCallCapture, VoiceTranscriptionConsent


class SQLVoiceCallRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_consent(self, *, provider: str, call_sid: str) -> VoiceTranscriptionConsent | None:
        statement = select(VoiceTranscriptionConsent).where(
            VoiceTranscriptionConsent.provider == provider,
            VoiceTranscriptionConsent.call_sid == call_sid,
        )
        return self._session.exec(statement).first()

    def add_consent(self, *, tenant_id: str, business_id: str, call_sid: str,
                    caller_phone: str | None, outcome: str, delivered_at: datetime,
                    acknowledged_at: datetime | None, disclosure_version: str,
                    disclosure_text: str, purpose: str, retention_policy: str) -> VoiceTranscriptionConsent:
        row = VoiceTranscriptionConsent(
            tenant_id=tenant_id, business_id=business_id, provider="twilio",
            call_sid=call_sid, caller_phone=caller_phone, outcome=outcome,
            transcription_permitted=(outcome == "accepted"),
            disclosure_version=disclosure_version, disclosure_text=disclosure_text,
            purpose=purpose, retention_policy=retention_policy,
            disclosure_delivered_at=delivered_at, acknowledged_at=acknowledged_at,
        )
        self._session.add(row)
        self._session.flush()
        return row

    def get_capture(self, *, provider: str, call_sid: str) -> VoiceCallCapture | None:
        statement = select(VoiceCallCapture).where(
            VoiceCallCapture.provider == provider, VoiceCallCapture.call_sid == call_sid,
        )
        return self._session.exec(statement).first()

    def add_capture(self, *, tenant_id: str, business_id: str, call_sid: str,
                    caller_phone: str) -> VoiceCallCapture:
        row = VoiceCallCapture(
            tenant_id=tenant_id, business_id=business_id, provider="twilio",
            call_sid=call_sid, caller_phone=caller_phone,
        )
        self._session.add(row)
        self._session.flush()
        return row
