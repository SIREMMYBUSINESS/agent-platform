"""Consent-gated voice turns that reuse the platform's appointment scheduler.

Spoken input is never copied into backend conversation messages, workflow context,
or booking-turn rows. A keyed HMAC digest supports turn retries; the raw transcript
remains in the Worker transcript store with its existing 30-day purge.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from sqlalchemy.exc import IntegrityError

from app.persistence.models import Business, Tenant
from app.persistence.unit_of_work import UnitOfWork
from app.services.escalation_service import EscalationService
from app.services.receptionist_intake_service import ReceptionistIntakeService
from app.services.scheduling_service import SchedulingService
from app.services.voice_call_service import TRANSCRIPTION_DISCLOSURE_VERSION


class VoiceBookingNotReady(Exception):
    """The call has not completed persisted affirmative transcription consent."""


class VoiceBookingScopeError(Exception):
    """The Call SID, caller, tenant, business, or lead capture do not match."""


class VoiceBookingTurnConflict(Exception):
    """A turn index was already used for different caller input or scope."""


@dataclass(frozen=True)
class VoiceBookingSnapshot:
    call_sid: str
    turn_index: int
    handled: bool
    intent: str
    response_text: str | None
    workflow_state: str | None
    appointment_id: str | None
    duplicate: bool


class VoiceBookingService:
    """Process booking-related turns against one persisted, tenant-scoped call."""

    def __init__(
        self, *, uow_factory: Callable[[], UnitOfWork], digest_secret: bytes,
        now_provider: Callable[[], datetime] | None = None,
        scheduler: SchedulingService | None = None,
        receptionist: ReceptionistIntakeService | None = None,
        escalation: EscalationService | None = None,
    ) -> None:
        if not isinstance(digest_secret, bytes) or len(digest_secret) < 32:
            raise ValueError("digest_secret must be at least 32 bytes")
        self._uow_factory = uow_factory
        self._digest_secret = digest_secret
        self._now = now_provider or (lambda: datetime.now(UTC))
        self._scheduler = scheduler or SchedulingService()
        self._receptionist = receptionist or ReceptionistIntakeService()
        self._escalation = escalation or EscalationService()

    @staticmethod
    def _scope_matches(row, *, tenant_id: str, business_id: str, caller_phone: str) -> bool:
        return (
            row.tenant_id == tenant_id
            and row.business_id == business_id
            and row.caller_phone == caller_phone
        )

    @staticmethod
    def _snapshot(row, *, duplicate: bool) -> VoiceBookingSnapshot:
        return VoiceBookingSnapshot(
            call_sid=row.call_sid, turn_index=row.turn_index,
            handled=row.handled, intent=row.intent, response_text=row.response_text,
            workflow_state=row.workflow_state,
            appointment_id=str(row.appointment_id) if row.appointment_id else None,
            duplicate=duplicate,
        )

    def _turn_digest(self, utterance: str) -> str:
        normalized = " ".join(utterance.casefold().split())
        # A keyed digest avoids making short spoken phrases dictionary-testable
        # from the persisted idempotency token alone.
        return hmac.new(self._digest_secret, normalized.encode("utf-8"), hashlib.sha256).hexdigest()

    @staticmethod
    def _duplicate_turn_violation(exc: IntegrityError) -> bool:
        diagnostic = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if diagnostic is not None:
            return diagnostic == "uq_voice_call_turn_index"
        message = str(exc.orig).lower().replace('"', "")
        return "uq_voice_call_turn_index" in message or (
            "unique constraint failed: voice_call_turns.provider, voice_call_turns.call_sid, voice_call_turns.turn_index"
            in message
        )

    @staticmethod
    def _appointment_change_request(utterance: str) -> bool:
        normalized = " ".join(utterance.casefold().split())
        if re.search(r"\b(cancel|reschedule|cancelar|reprogramar|annuler|reporter|décaler|decaler)\b", normalized):
            return True
        return any(term in normalized for term in (
            "move my appointment", "move appointment", "change my appointment",
            "change the appointment", "change appointment", "cambiar mi cita",
            "cambiar la cita", "mover mi cita", "modificar mi cita",
            "annuler mon rendez-vous", "reporter mon rendez-vous", "déplacer mon rendez-vous", "modifier mon rendez-vous",
        ))

    @staticmethod
    def _service_choice(utterance: str, services: list) -> object | None:
        normalized = " ".join(utterance.casefold().split()).strip(" .,!?")
        for service in services:
            name = service.name.casefold()
            if normalized in {name, f"the {name}", f"{name} please"}:
                return service
        ordinal = {
            "1": 0, "first": 0, "the first": 0, "option 1": 0, "opción 1": 0, "opcion 1": 0, "primero": 0, "primera": 0, "uno": 0, "una": 0,
            "2": 1, "second": 1, "the second": 1, "option 2": 1, "opción 2": 1, "opcion 2": 1, "segundo": 1, "segunda": 1, "dos": 1,
            "3": 2, "third": 2, "the third": 2, "option 3": 2, "opción 3": 2, "opcion 3": 2, "tercero": 2, "tercera": 2, "tres": 2,
            "4": 3, "fourth": 3, "the fourth": 3, "option 4": 3, "opción 4": 3, "opcion 4": 3, "cuarto": 3, "cuarta": 3, "cuatro": 3,
            "5": 4, "fifth": 4, "the fifth": 4, "option 5": 4, "opción 5": 4, "opcion 5": 4, "quinto": 4, "quinta": 4, "cinco": 4,
            "6": 5, "sixth": 5, "the sixth": 5, "option 6": 5, "opción 6": 5, "opcion 6": 5, "sexto": 5, "sexta": 5, "seis": 5,
            "7": 6, "seventh": 6, "the seventh": 6, "option 7": 6, "opción 7": 6, "opcion 7": 6, "séptimo": 6, "septimo": 6, "siete": 6,
            "8": 7, "eighth": 7, "the eighth": 7, "option 8": 7, "opción 8": 7, "opcion 8": 7, "octavo": 7, "octava": 7, "ocho": 7,
        }.get(normalized)
        ordered = sorted(services, key=lambda row: row.name.casefold())
        return ordered[ordinal] if ordinal is not None and ordinal < len(ordered) else None

    @staticmethod
    def _service_selection_prompt(services: list, *, language: str = "en") -> str:
        ordered = sorted(services, key=lambda row: row.name.casefold())[:8]
        choices = "; ".join(f"{index}) {row.name}" for index, row in enumerate(ordered, 1))
        if language == "es":
            return f"¿Qué servicio desea reservar? Ofrecemos: {choices}. Diga el número o el nombre del servicio."
        if language == "fr":
            return f"Quel service souhaitez-vous réserver ? Nous proposons : {choices}. Dites le numéro ou le nom du service."
        return f"Which service would you like to book? We offer: {choices}. Please say the number or the service name."

    @staticmethod
    def _transition(uow: UnitOfWork, *, tenant_id: str, business_id: str,
                    conversation_id, call_sid: str, turn_index: int,
                    state: str, context: dict | None = None) -> None:
        safe_context = {"provider": "twilio", "call_sid": call_sid, "turn_index": turn_index}
        if context:
            safe_context.update(context)
        uow.workflows.append(
            tenant_id=tenant_id, conversation_id=conversation_id,
            state=state, context=safe_context,
        )
        uow.events.add(
            tenant_id=tenant_id, business_id=business_id,
            conversation_id=conversation_id, event_type="voice.booking.state.changed",
            payload={"state": state, "turn_index": turn_index},
            source="voice_booking_service", correlation_id=f"voice:{call_sid}",
        )

    def handle_turn(
        self, *, tenant_id: str, business_id: str, call_sid: str,
        caller_phone: str, turn_index: int, utterance: str, language: str = "en",
    ) -> VoiceBookingSnapshot:
        if language not in {"en", "es", "fr"}:
            raise ValueError("language must be 'en', 'es', or 'fr'")
        cleaned = " ".join(utterance.split())
        if not cleaned or len(cleaned) > 4000:
            raise ValueError("utterance must contain 1 to 4000 characters")
        if not 1 <= turn_index <= 100:
            raise ValueError("turn_index must be between 1 and 100")
        digest = self._turn_digest(cleaned)
        try:
            with self._uow_factory() as uow:
                tenant: Tenant | None = uow.tenants.get(tenant_id=tenant_id)
                business: Business | None = uow.businesses.get(
                    tenant_id=tenant_id, business_id=business_id,
                )
                if tenant is None or business is None:
                    raise VoiceBookingScopeError("voice call scope is unavailable")

                # Locking the call-capture anchor serializes concurrent turn delivery
                # for this Call SID before checking or creating its idempotency row.
                capture = uow.voice_calls.get_capture_for_update(
                    provider="twilio", call_sid=call_sid,
                )
                consent = uow.voice_calls.get_consent(provider="twilio", call_sid=call_sid)
                if capture is None or not self._scope_matches(
                    capture, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ):
                    raise VoiceBookingScopeError("voice call capture is unavailable for this scope")
                if consent is None or not self._scope_matches(
                    consent, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ):
                    raise VoiceBookingNotReady("persisted affirmative transcription consent is required")
                if (
                    consent.outcome != "accepted"
                    or consent.transcription_permitted is not True
                    or consent.disclosure_version not in {"voice-transcription-v2", TRANSCRIPTION_DISCLOSURE_VERSION}
                    or consent.acknowledged_at is None
                ):
                    raise VoiceBookingNotReady("persisted affirmative transcription consent is required")
                if not capture.contact_id or not capture.lead_id:
                    raise VoiceBookingScopeError("voice call CRM capture is incomplete")

                contact = uow.contacts.get(tenant_id=tenant_id, contact_id=capture.contact_id)
                if contact is None or contact.business_id != business_id:
                    raise VoiceBookingScopeError("voice call contact is unavailable for this scope")

                existing = uow.voice_calls.get_turn(
                    provider="twilio", call_sid=call_sid, turn_index=turn_index,
                )
                if existing is not None:
                    if (
                        existing.tenant_id != tenant_id
                        or existing.business_id != business_id
                        or existing.input_digest != digest
                    ):
                        raise VoiceBookingTurnConflict("turn index is already bound to different caller input")
                    return self._snapshot(existing, duplicate=True)

                now = self._now()
                if now.tzinfo is None or now.utcoffset() is None:
                    raise ValueError("now_provider must return a timezone-aware datetime")
                now = now.astimezone(UTC)
                correlation_id = f"voice:{call_sid}"
                conversation = uow.conversations.get_by_correlation_id(
                    tenant_id=tenant_id, business_id=business_id,
                    correlation_id=correlation_id,
                )
                services = uow.services.list_active(
                    tenant_id=tenant_id, business_id=business_id,
                )
                classification = self._receptionist.classify(
                    cleaned, service_names=tuple(item.name for item in services),
                )
                intent = classification.intent
                handled = False
                response_text: str | None = None
                workflow_state: str | None = None
                appointment_id = None
                event_conversation_id = conversation.id if conversation is not None else None

                # If the prior voice turn asked which service to book, resolve the
                # next utterance as a service choice before interpreting "1" as a
                # proposed appointment slot.
                if (
                    conversation is not None
                    and conversation.workflow_state == "voice_booking_select_service"
                    and intent != "urgent"
                    and not self._appointment_change_request(cleaned)
                ):
                    selected = self._service_choice(cleaned, services)
                    if selected is None and intent in {"appointment", "appointment_confirmation"}:
                        selected = next((item for item in services
                                         if item.name.casefold() in cleaned.casefold()), None)
                    if selected is not None or intent in {"appointment", "appointment_confirmation"}:
                        prior = next((item for item in reversed(uow.workflows.history(
                            tenant_id=tenant_id, conversation_id=conversation.id,
                        )) if item.state == "voice_booking_select_service"), None)
                        if selected is None:
                            handled = True
                            intent = "appointment"
                            workflow_state = "voice_booking_select_service"
                            response_text = self._service_selection_prompt(services, language=language)
                            event_conversation_id = conversation.id
                        else:
                            date_preference = prior.context.get("date_preference") if prior else None
                            weekday_preference = prior.context.get("weekday_preference") if prior else None
                            time_preference = prior.context.get("time_preference") if prior else None
                            booking_text = f"appointment for {selected.name}"
                            scheduled = self._scheduler.propose(
                                uow=uow, tenant_id=tenant_id, business_id=business_id,
                                contact_id=contact.id, conversation_id=conversation.id,
                                text=booking_text, now=now, contact_timezone=contact.timezone,
                                source="inbound", preferred_date=date_preference,
                                preferred_weekday=weekday_preference,
                                preferred_time=time_preference, voice_mode=True, language=language,
                            )
                            handled = True
                            intent = "appointment"
                            if scheduled is None:
                                self._escalation.create_ticket(
                                    uow=uow, tenant_id=tenant_id, business_id=business_id,
                                    contact_id=contact.id, conversation_id=conversation.id,
                                    reason="voice appointment booking had no safe available slot",
                                    priority="normal",
                                )
                                workflow_state = "escalated"
                                response_text = (
                                    "No puedo confirmar un horario disponible y seguro en este momento. Pediré al equipo que se comunique con usted."
                                    if language == "es" else
                                    "Je ne peux pas confirmer un créneau disponible et sûr pour le moment. Je demanderai à l'équipe de vous recontacter."
                                    if language == "fr" else
                                    "I cannot confirm a safe available time right now. I will ask the team to follow up with you."
                                )
                            else:
                                workflow_state = "appointment_proposed"
                                appointment_id = scheduled.appointment.id
                                response_text = scheduled.response
                            event_conversation_id = conversation.id

                if not handled and intent == "urgent":
                    if conversation is None:
                        conversation = uow.conversations.create(
                            tenant_id=tenant_id, business_id=business_id,
                            contact_id=contact.id, channel="phone",
                            correlation_id=correlation_id,
                        )
                    self._escalation.create_ticket(
                        uow=uow, tenant_id=tenant_id, business_id=business_id,
                        contact_id=contact.id, conversation_id=conversation.id,
                        reason="urgent language detected during inbound voice call",
                        priority="urgent",
                    )
                    handled = True
                    workflow_state = "escalated"
                    response_text = (
                        "He avisado al equipo. Si se trata de una emergencia médica o de seguridad inmediata, cuelgue y llame ahora a los servicios de emergencia locales."
                        if language == "es" else
                        "J'ai alerté l'équipe. En cas d'urgence médicale ou de sécurité immédiate, raccrochez et appelez les services d'urgence locaux."
                        if language == "fr" else
                        "I have flagged this for the team. If this is an immediate medical or safety emergency, "
                        "please hang up and contact your local emergency services now."
                    )
                    event_conversation_id = conversation.id

                if not handled and intent == "appointment" and self._appointment_change_request(cleaned):
                    if conversation is None:
                        conversation = uow.conversations.create(
                            tenant_id=tenant_id, business_id=business_id,
                            contact_id=contact.id, channel="phone",
                            correlation_id=correlation_id,
                        )
                    self._escalation.create_ticket(
                        uow=uow, tenant_id=tenant_id, business_id=business_id,
                        contact_id=contact.id, conversation_id=conversation.id,
                        reason="caller requested cancellation or rescheduling of an appointment",
                        priority="normal",
                    )
                    handled = True
                    workflow_state = "escalated"
                    response_text = (
                        "Puedo pedir al equipo que le ayude a cambiar o cancelar una cita existente. Ya les he enviado su solicitud para que se comuniquen con usted."
                        if language == "es" else
                        "Je peux demander à l'équipe de vous aider à modifier ou annuler un rendez-vous existant. Je lui ai transmis votre demande afin qu'elle vous recontacte."
                        if language == "fr" else
                        "I can ask the team to help change or cancel an existing appointment. "
                        "I have passed your request to them for follow-up."
                    )
                    event_conversation_id = conversation.id

                if not handled and intent == "appointment":
                    if conversation is None:
                        conversation = uow.conversations.create(
                            tenant_id=tenant_id, business_id=business_id,
                            contact_id=contact.id, channel="phone",
                            correlation_id=correlation_id,
                        )
                    existing_proposal = uow.appointments.for_conversation(
                        tenant_id=tenant_id, business_id=business_id,
                        conversation_id=conversation.id,
                    )
                    if existing_proposal is not None and existing_proposal.status == "proposed":
                        handled = True
                        workflow_state = "appointment_proposed"
                        appointment_id = existing_proposal.id
                        response_text = (
                            "Ya le ofrecí horarios para esta llamada. Diga el número de la opción que prefiere o pida que el equipo se comunique con usted."
                            if language == "es" else
                            "Je vous ai déjà proposé des horaires pour cet appel. Dites le numéro de l'option souhaitée ou demandez à l'équipe de vous recontacter."
                            if language == "fr" else
                            "I already offered appointment times for this call. Please say the number of your "
                            "preferred option, or ask me to have the team follow up."
                        )
                    else:
                        matching_service = next((service for service in services
                                                 if service.name.casefold() in cleaned.casefold()), None)
                        if len(services) > 1 and matching_service is None:
                            handled = True
                            workflow_state = "voice_booking_select_service"
                            response_text = self._service_selection_prompt(services, language=language)
                            self._transition(
                                uow, tenant_id=tenant_id, business_id=business_id,
                                conversation_id=conversation.id, call_sid=call_sid,
                                turn_index=turn_index, state=workflow_state,
                                context={
                                    "date_preference": classification.entities.get("date_preference"),
                                    "weekday_preference": classification.entities.get("weekday_preference"),
                                    "time_preference": classification.entities.get("time_preference"),
                                },
                            )
                            event_conversation_id = conversation.id
                        else:
                            scheduled = self._scheduler.propose(
                                uow=uow, tenant_id=tenant_id, business_id=business_id,
                                contact_id=contact.id, conversation_id=conversation.id,
                                text=cleaned, now=now, contact_timezone=contact.timezone,
                                source="inbound",
                                preferred_date=classification.entities.get("date_preference"),
                                preferred_weekday=classification.entities.get("weekday_preference"),
                                preferred_time=classification.entities.get("time_preference"),
                                voice_mode=True, language=language,
                            )
                            handled = True
                            if scheduled is None:
                                self._escalation.create_ticket(
                                    uow=uow, tenant_id=tenant_id, business_id=business_id,
                                    contact_id=contact.id, conversation_id=conversation.id,
                                    reason="voice appointment booking had no safe available slot",
                                    priority="normal",
                                )
                                workflow_state = "escalated"
                                response_text = (
                                    "No puedo confirmar un horario disponible y seguro en este momento. Pediré al equipo que se comunique con usted."
                                    if language == "es" else
                                    "Je ne peux pas confirmer un créneau disponible et sûr pour le moment. Je demanderai à l'équipe de vous recontacter."
                                    if language == "fr" else
                                    "I cannot confirm a safe available time right now. I will ask the team to follow up with you."
                                )
                            else:
                                workflow_state = "appointment_proposed"
                                appointment_id = scheduled.appointment.id
                                response_text = scheduled.response
                            event_conversation_id = conversation.id

                if not handled and intent == "appointment_confirmation":
                    if conversation is not None and conversation.workflow_state == "appointment_proposed":
                        proposed = uow.appointments.for_conversation(
                            tenant_id=tenant_id, business_id=business_id,
                            conversation_id=conversation.id,
                        )
                        if proposed is not None and proposed.status == "proposed":
                            scheduled = self._scheduler.confirm(
                                uow=uow, tenant_id=tenant_id, business_id=business_id,
                                contact_id=contact.id, contact_timezone=contact.timezone,
                                now=now, appointment_id=proposed.id, selection_text=cleaned,
                                language=language,
                            )
                            if scheduled is not None:
                                handled = True
                                appointment_id = scheduled.appointment.id
                                workflow_state = "appointment_proposed" if scheduled.reproposed else "appointment_confirmed"
                                response_text = scheduled.response
                                event_conversation_id = conversation.id
                    if not handled:
                        handled = True
                        intent = "appointment_confirmation"
                        response_text = (
                            "No tengo una opción de cita activa para esta llamada. ¿Desea que le ofrezca horarios?"
                            if language == "es" else
                            "Je n'ai pas de proposition de rendez-vous active pour cet appel. Souhaitez-vous que je vous propose des horaires ?"
                            if language == "fr" else
                            "I do not have an active appointment choice for this call. Would you like me to offer times?"
                        )
                        workflow_state = conversation.workflow_state if conversation else None

                if handled and conversation is not None and workflow_state and (
                    conversation.workflow_state != workflow_state
                ):
                    # Service-selection already writes its state above to persist
                    # preference entities without retaining caller transcript text.
                    if workflow_state != "voice_booking_select_service":
                        self._transition(
                            uow, tenant_id=tenant_id, business_id=business_id,
                            conversation_id=conversation.id, call_sid=call_sid,
                            turn_index=turn_index, state=workflow_state,
                            context={"appointment_id": str(appointment_id)} if appointment_id else None,
                        )
                    event_conversation_id = conversation.id

                row = uow.voice_calls.add_turn(
                    tenant_id=tenant_id, business_id=business_id,
                    call_sid=call_sid, turn_index=turn_index, input_digest=digest,
                    intent=intent, handled=handled, response_text=response_text,
                    workflow_state=workflow_state,
                    conversation_id=event_conversation_id,
                    appointment_id=appointment_id,
                )
                return self._snapshot(row, duplicate=False)
        except IntegrityError as exc:
            if not self._duplicate_turn_violation(exc):
                raise
            with self._uow_factory() as uow:
                capture = uow.voice_calls.get_capture(provider="twilio", call_sid=call_sid)
                existing = uow.voice_calls.get_turn(
                    provider="twilio", call_sid=call_sid, turn_index=turn_index,
                )
                if capture is None or not self._scope_matches(
                    capture, tenant_id=tenant_id, business_id=business_id,
                    caller_phone=caller_phone,
                ) or existing is None:
                    raise VoiceBookingScopeError("voice call scope is unavailable")
                if existing.input_digest != digest:
                    raise VoiceBookingTurnConflict("turn index is already bound to different caller input")
                return self._snapshot(existing, duplicate=True)


__all__ = [
    "VoiceBookingNotReady", "VoiceBookingScopeError", "VoiceBookingService",
    "VoiceBookingSnapshot", "VoiceBookingTurnConflict",
]
