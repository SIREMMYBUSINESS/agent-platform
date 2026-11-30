"""Tenant-scoped persistence for inbound voice consent and Call SID correlation."""
from __future__ import annotations

from datetime import datetime
from sqlmodel import Session, select

from app.persistence.models import VoiceCallCapture, VoiceCallTurn, VoiceTranscriptionConsent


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

    def get_capture_for_update(self, *, provider: str, call_sid: str) -> VoiceCallCapture | None:
        statement = select(VoiceCallCapture).where(
            VoiceCallCapture.provider == provider, VoiceCallCapture.call_sid == call_sid,
        ).with_for_update()
        return self._session.exec(statement).first()

    def get_turn(self, *, provider: str, call_sid: str, turn_index: int) -> VoiceCallTurn | None:
        statement = select(VoiceCallTurn).where(
            VoiceCallTurn.provider == provider,
            VoiceCallTurn.call_sid == call_sid,
            VoiceCallTurn.turn_index == turn_index,
        )
        return self._session.exec(statement).first()

    def add_turn(
        self, *, tenant_id: str, business_id: str, call_sid: str, turn_index: int,
        input_digest: str, intent: str, handled: bool, response_text: str | None,
        workflow_state: str | None, conversation_id=None, appointment_id=None,
    ) -> VoiceCallTurn:
        row = VoiceCallTurn(
            tenant_id=tenant_id, business_id=business_id, provider="twilio",
            call_sid=call_sid, turn_index=turn_index, input_digest=input_digest,
            intent=intent, handled=handled, response_text=response_text,
            workflow_state=workflow_state, conversation_id=conversation_id,
            appointment_id=appointment_id,
        )
        self._session.add(row)
        self._session.flush()
        return row
