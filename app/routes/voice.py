"""Authenticated voice gateway operations and tenant-scoped outbound call requests."""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.config import settings
from app.integrations.bootstrap_example import build_calendar_provider

from app.auth.dependencies import get_auth_uow_factory, require_role, require_tenant_home_region
from app.auth.voice_gateway import require_voice_gateway
from app.persistence.session import session_factory
from app.persistence.unit_of_work import UnitOfWork
from app.queue.contracts import QueueTaskView
from app.queue.service import QueueTaskConflict, QueueAuthorizationError
from app.security import AuthenticatedPrincipal
from app.services.voice_delivery_service import VoiceDeliveryBlocked, VoiceDeliveryService
from app.services.voice_number_resolver import VoiceNumberNotFound, VoiceNumberResolver
from app.services.voice_call_service import (
    VoiceCallProvisioningError, VoiceCallScopeError, VoiceCallService,
)
from app.services.voice_booking_service import (
    VoiceBookingNotReady, VoiceBookingScopeError, VoiceBookingService,
    VoiceBookingTurnConflict,
)
from app.services.scheduling_service import SchedulingService


router = APIRouter(prefix="/voice", tags=["voice"])


class OutboundCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_id: str = Field(min_length=1, max_length=160)
    contact_id: str = Field(min_length=1, max_length=160)


class ResolveNumberResponse(BaseModel):
    """Server-resolved scope and inbound budget for a dialed number."""
    model_config = ConfigDict(extra="forbid")
    tenant_id: str
    business_id: str
    voice_calls_per_minute: int = Field(ge=1, le=60)
    default_language: str


class VoiceRateLimitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calls_per_minute: int = Field(ge=1, le=60)


class VoiceTranscriptionConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=160)
    business_id: str = Field(min_length=1, max_length=160)
    call_sid: str = Field(pattern=r"^CA[0-9a-fA-F]{32}$")
    caller_phone: str | None = Field(default=None, pattern=r"^\+[1-9][0-9]{6,14}$")
    outcome: Literal["accepted", "declined", "unanswered"]
    disclosure_delivered_at: AwareDatetime


class VoiceCallCaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=160)
    business_id: str = Field(min_length=1, max_length=160)
    call_sid: str = Field(pattern=r"^CA[0-9a-fA-F]{32}$")
    caller_phone: str = Field(pattern=r"^\+[1-9][0-9]{6,14}$")


class VoiceCallTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=160)
    business_id: str = Field(min_length=1, max_length=160)
    call_sid: str = Field(pattern=r"^CA[0-9a-fA-F]{32}$")
    caller_phone: str = Field(pattern=r"^\+[1-9][0-9]{6,14}$")
    turn_index: int = Field(ge=1, le=100)
    utterance: str = Field(min_length=1, max_length=4000)
    language: Literal["en", "es", "fr"] = "en"


class VoiceCallTurnResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_sid: str
    turn_index: int
    handled: bool
    intent: str
    response_text: str | None
    workflow_state: str | None
    appointment_id: str | None
    duplicate: bool


def get_voice_call_service() -> VoiceCallService:
    return VoiceCallService(uow_factory=lambda: UnitOfWork(session_factory))


def get_voice_booking_service() -> VoiceBookingService:
    # Reuse the configured high-entropy gateway key digest as an HMAC secret;
    # raw caller utterances are never retained in booking idempotency records.
    digest_secret = (settings.voice_gateway_key_sha256 or hashlib.sha256(
        b"voice-gateway-unconfigured-digest-key"
    ).hexdigest()).encode("ascii")
    calendar_provider = build_calendar_provider() if settings.provider_secrets_dir else None
    return VoiceBookingService(
        uow_factory=lambda: UnitOfWork(session_factory),
        digest_secret=digest_secret,
        scheduler=SchedulingService(calendar_provider=calendar_provider),
    )


def get_voice_number_resolver(
    directory_uow_factory=Depends(get_auth_uow_factory),
) -> VoiceNumberResolver:
    return VoiceNumberResolver(
        directory_uow_factory=directory_uow_factory,
        business_uow_factory=lambda: UnitOfWork(session_factory),
        region_guard=lambda tenant_id: require_tenant_home_region(tenant_id),
    )


def get_voice_delivery_service() -> VoiceDeliveryService:
    return VoiceDeliveryService(
        uow_factory=lambda: UnitOfWork(session_factory), provider=None,
    )


@router.post("/calls", response_model=QueueTaskView, status_code=202)
def request_outbound_call(
    request: OutboundCallRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=160),
    principal: AuthenticatedPrincipal = Depends(require_role("campaign_writer")),
    service: VoiceDeliveryService = Depends(get_voice_delivery_service),
) -> QueueTaskView:
    try:
        return service.enqueue(
            principal, business_id=request.business_id, contact_id=request.contact_id,
            idempotency_key=idempotency_key,
        )
    except VoiceDeliveryBlocked as exc:
        raise HTTPException(403, "Call is not permitted for this contact and business scope") from exc
    except QueueTaskConflict as exc:
        raise HTTPException(409, "Idempotency key was already used for different call data") from exc
    except QueueAuthorizationError as exc:
        raise HTTPException(403, "Call is not permitted for this tenant and business scope") from exc


@router.get(
    "/resolve-number", response_model=ResolveNumberResponse,
    responses={404: {"description": "Number is not provisioned for voice"}},
)
def resolve_number(
    response: Response,
    to: str = Query(pattern=r"^\+[1-9][0-9]{6,14}$", description="Dialed number in E.164 format"),
    _gateway: None = Depends(require_voice_gateway),
    resolver: VoiceNumberResolver = Depends(get_voice_number_resolver),
) -> ResolveNumberResponse:
    """Resolve a dialed number to its tenant and business for the voice gateway."""
    response.headers["Cache-Control"] = "no-store"
    try:
        resolved = resolver.resolve(to)
    except VoiceNumberNotFound:
        raise HTTPException(404, "Voice number is not provisioned") from None
    return ResolveNumberResponse(
        tenant_id=resolved.tenant_id, business_id=resolved.business_id,
        voice_calls_per_minute=resolved.voice_calls_per_minute,
        default_language=resolved.default_language,
    )


@router.get("/transcription-consent", response_model=None)
def get_transcription_consent(
    response: Response,
    tenant_id: str = Query(min_length=1, max_length=160),
    business_id: str = Query(min_length=1, max_length=160),
    call_sid: str = Query(pattern=r"^CA[0-9a-fA-F]{32}$"),
    caller_phone: str | None = Query(default=None, pattern=r"^\+[1-9][0-9]{6,14}$"),
    _gateway: None = Depends(require_voice_gateway),
    service: VoiceCallService = Depends(get_voice_call_service),
) -> dict[str, str | bool | None] | Response:
    """Read the immutable transcription decision for one authenticated call scope."""
    response.headers["Cache-Control"] = "no-store"
    require_tenant_home_region(tenant_id)
    try:
        result = service.get_transcription_consent(
            tenant_id=tenant_id, business_id=business_id, call_sid=call_sid,
            caller_phone=caller_phone,
        )
    except VoiceCallScopeError:
        raise HTTPException(404, "Voice call not found") from None
    except VoiceCallProvisioningError:
        raise HTTPException(404, "Voice call not found") from None
    if result is None:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    return {
        "call_sid": result.call_sid, "outcome": result.outcome,
        "transcription_permitted": result.transcription_permitted,
        "disclosure_version": result.disclosure_version,
        "disclosure_text": result.disclosure_text, "purpose": result.purpose,
        "retention_policy": result.retention_policy,
        "acknowledged_at": result.acknowledged_at.isoformat() if result.acknowledged_at else None,
    }


@router.post("/transcription-consent", status_code=201)
def record_transcription_consent(
    request: VoiceTranscriptionConsentRequest,
    response: Response,
    _gateway: None = Depends(require_voice_gateway),
    service: VoiceCallService = Depends(get_voice_call_service),
) -> dict[str, str | bool | None]:
    """Persist a first-write-wins consent decision before any speech-to-text socket opens."""
    response.headers["Cache-Control"] = "no-store"
    require_tenant_home_region(request.tenant_id)
    try:
        result = service.record_transcription_consent(
            tenant_id=request.tenant_id, business_id=request.business_id,
            call_sid=request.call_sid, caller_phone=request.caller_phone,
            outcome=request.outcome,
            disclosure_delivered_at=request.disclosure_delivered_at,
        )
    except VoiceCallScopeError:
        raise HTTPException(409, "Call SID is already bound to a different call or consent decision") from None
    except VoiceCallProvisioningError:
        raise HTTPException(404, "Voice call scope is not provisioned") from None
    return {
        "call_sid": result.call_sid, "outcome": result.outcome,
        "transcription_permitted": result.transcription_permitted,
        "disclosure_version": result.disclosure_version,
        "disclosure_text": result.disclosure_text, "purpose": result.purpose,
        "retention_policy": result.retention_policy,
        "acknowledged_at": result.acknowledged_at.isoformat() if result.acknowledged_at else None,
    }


@router.post("/calls/capture", status_code=201)
def capture_inbound_voice_call(
    request: VoiceCallCaptureRequest,
    response: Response,
    _gateway: None = Depends(require_voice_gateway),
    service: VoiceCallService = Depends(get_voice_call_service),
) -> dict[str, str | bool]:
    """Idempotently create or reuse the tenant-scoped contact and lead for a call SID."""
    response.headers["Cache-Control"] = "no-store"
    require_tenant_home_region(request.tenant_id)
    try:
        result = service.capture_inbound_call(
            tenant_id=request.tenant_id, business_id=request.business_id,
            call_sid=request.call_sid, caller_phone=request.caller_phone,
        )
    except VoiceCallScopeError:
        raise HTTPException(409, "Call SID is already bound to a different call or caller") from None
    except VoiceCallProvisioningError:
        raise HTTPException(404, "Voice call scope is not provisioned") from None
    return {
        "call_sid": result.call_sid, "tenant_id": result.tenant_id,
        "business_id": result.business_id, "contact_id": result.contact_id,
        "lead_id": result.lead_id, "idempotent": result.idempotent,
    }


@router.post("/calls/turn", response_model=VoiceCallTurnResponse)
def process_voice_call_turn(
    request: VoiceCallTurnRequest,
    response: Response,
    _gateway: None = Depends(require_voice_gateway),
    service: VoiceBookingService = Depends(get_voice_booking_service),
) -> VoiceCallTurnResponse:
    """Route one consented voice utterance through the existing booking workflow.

    The endpoint persists a digest and action result, not the spoken utterance. A
    stable Call SID + turn index makes Worker retries idempotent.
    """
    response.headers["Cache-Control"] = "no-store"
    if not request.utterance.strip():
        raise HTTPException(422, "utterance must contain non-whitespace text")
    require_tenant_home_region(request.tenant_id)
    try:
        result = service.handle_turn(
            tenant_id=request.tenant_id, business_id=request.business_id,
            call_sid=request.call_sid, caller_phone=request.caller_phone,
            turn_index=request.turn_index, utterance=request.utterance,
            language=request.language,
        )
    except VoiceBookingNotReady:
        raise HTTPException(409, "A persisted affirmative transcription decision is required") from None
    except VoiceBookingScopeError:
        raise HTTPException(404, "Voice call is not available for this scope") from None
    except VoiceBookingTurnConflict:
        raise HTTPException(409, "Voice turn index was already used for different caller input") from None
    return VoiceCallTurnResponse(
        call_sid=result.call_sid, turn_index=result.turn_index,
        handled=result.handled, intent=result.intent,
        response_text=result.response_text, workflow_state=result.workflow_state,
        appointment_id=result.appointment_id, duplicate=result.duplicate,
    )


@router.put("/businesses/{business_id}/voice-rate-limit")
def set_business_voice_rate_limit(
    business_id: str,
    request: VoiceRateLimitRequest,
    principal: AuthenticatedPrincipal = Depends(require_role("business_onboarder")),
) -> dict[str, int | str]:
    """Set the tenant-scoped per-business inbound call budget."""
    with UnitOfWork(session_factory) as uow:
        business = uow.businesses.get(
            tenant_id=principal.tenant_id, business_id=business_id,
        )
        if business is None:
            raise HTTPException(404, "Business not found")
        business.voice_calls_per_minute = request.calls_per_minute
    return {
        "business_id": business_id,
        "voice_calls_per_minute": request.calls_per_minute,
    }


__all__ = [
    "get_voice_booking_service", "get_voice_call_service", "get_voice_delivery_service",
    "get_voice_number_resolver", "router",
]
