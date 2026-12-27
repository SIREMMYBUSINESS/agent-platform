from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.responses import PlainTextResponse
from sqlalchemy import text

from app.auth.dependencies import get_authenticated_principal, require_role
from app.security import AuthenticatedPrincipal
from app.auth.principal_resolver import AuthorizationError
from app.routes.conversations import router as conversation_router
from app.routes.conversation_sms import router as conversation_sms_router
from app.routes.contact_conversations import router as contact_conversation_router
from app.routes.auth import router as workspace_auth_router
from app.routes.provider_webhooks import router as provider_webhook_router
from app.routes.provider_ingress import router as provider_ingress_router
from app.routes.voice import router as voice_router
from app.routes.workflows import router as workflow_router
from app.routes.optimization import router as optimization_router
from app.routes.regions import router as region_router
from app.routes.verticals import router as vertical_router
from app.routes.workspace_staff_mappings import router as workspace_staff_mapping_router
from app.routes.staff_availability import router as staff_availability_router
from app.routes.public_demo_chat import router as public_demo_chat_router
from app.services.conversation_service import ConversationConflictError
from app.services.outreach_execution import (
    OutreachConflict, OutreachNotEligible, OutreachNotFound, RateLimitExceeded,
)
from app.services.recipient_selection import RecipientSelectionError
from app.services.outreach_submission_gate import (
    OutreachSubmissionsPaused, is_outreach_producer_request, submissions_enabled,
)

from app.config import settings
from app.schemas import InboundRequest, InboundResponse, QueuedInboundRequest, RuntimeConfigurationResponse
from app.persistence.session import control_session_factory, session_factory
from app.persistence.unit_of_work import UnitOfWork
from app.services.inbound import (
    InboundProvisioningError,
    InboundService,
    InboundTenantMismatchError,
)
from app.routes.leads import router as lead_router
from app.services.lead_import_service import (
    LeadConfigurationError,
    LeadProvisioningError,
    LeadTenantMismatchError,
)
from app.routes.campaigns import router as campaign_router
from app.services.campaign_service import (
    CampaignConfigurationError,
    CampaignNotFoundError,
    CampaignProvisioningError,
    CampaignStateError,
    CampaignTenantMismatchError,
)
from app.services.enrollment_service import CampaignEligibilityError
from app.services.reply_service import CampaignReplyNotFoundError, CampaignReplyTenantMismatchError
from app.observability.logging import configure_structured_logging
from app.observability.middleware import ObservabilityMiddleware
from app.openapi_contract import install_openapi_contract
from app.observability.metrics import metrics
from app.observability.health import check_components
from app.observability.collectors import (
    refresh_optimization_health, refresh_outreach_outcome_unknown, refresh_queue_depths,
)
from app.queue.contracts import QueueDomain, QueueTaskSubmission, QueueTaskView
from app.queue.service import QueueAuthorizationError, QueueTaskConflict, QueueTaskService
from uuid import uuid4

configure_structured_logging(settings.log_level)
app = FastAPI(title=settings.app_name)
app.add_middleware(ObservabilityMiddleware)


@app.middleware("http")
async def outreach_submission_pause(request: Request, call_next):
    """Reject every classified outreach producer path while the global switch is off."""
    if (not submissions_enabled()
            and is_outreach_producer_request(request.method, request.url.path)):
        return JSONResponse(
            status_code=503,
            content={"detail": "Outreach submissions are temporarily paused"},
            headers={"Retry-After": "300", "Cache-Control": "no-store"},
        )
    return await call_next(request)


def combined_cors_origins(
    cors_origins: list[str], public_demo_origins: list[str]
) -> list[str]:
    """Return a stable, duplicate-free union of explicitly allowed browser origins."""
    return list(dict.fromkeys([*cors_origins, *public_demo_origins]))


def install_cors_middleware(application: FastAPI, allowed_origins: list[str]) -> None:
    """Allow browser access only from explicitly configured UI origins."""
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization", "Content-Type", "Idempotency-Key",
            "X-Correlation-ID", "X-Request-ID", "traceparent",
        ],
        max_age=600,
    )


install_cors_middleware(
    app, combined_cors_origins(settings.cors_allowed_origins, settings.public_demo_allowed_origins)
)
install_openapi_contract(app)
app.include_router(lead_router)
app.include_router(campaign_router)
app.include_router(conversation_router)
app.include_router(conversation_sms_router)
app.include_router(contact_conversation_router)
app.include_router(workspace_auth_router)
app.include_router(provider_webhook_router)
app.include_router(provider_ingress_router)
app.include_router(voice_router)
app.include_router(workflow_router)
app.include_router(optimization_router)
app.include_router(region_router)
app.include_router(vertical_router)
app.include_router(workspace_staff_mapping_router)
app.include_router(staff_availability_router)
app.include_router(public_demo_chat_router)


@app.exception_handler(OutreachSubmissionsPaused)
async def outreach_submissions_paused_handler(request: Request, exc: OutreachSubmissionsPaused) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"detail": "Outreach submissions are temporarily paused"},
        headers={"Retry-After": "300", "Cache-Control": "no-store"},
    )


@app.exception_handler(AuthorizationError)
async def authorization_error_handler(request: Request, exc: AuthorizationError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": "Access denied"})


@app.exception_handler(ConversationConflictError)
async def conversation_conflict_handler(request: Request, exc: ConversationConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(OutreachConflict)
async def outreach_conflict_handler(request: Request, exc: OutreachConflict) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(OutreachNotFound)
async def outreach_not_found_handler(request: Request, exc: OutreachNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Outreach resource not found"})


@app.exception_handler(OutreachNotEligible)
async def outreach_not_eligible_handler(request: Request, exc: OutreachNotEligible) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": "Recipient is not eligible for outreach"})


@app.exception_handler(RateLimitExceeded)
async def outreach_rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(status_code=429, content={"detail": str(exc)})


@app.exception_handler(RecipientSelectionError)
async def recipient_selection_handler(request: Request, exc: RecipientSelectionError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Campaign not found or unavailable"})


def get_inbound_service(principal: AuthenticatedPrincipal = Depends(get_authenticated_principal)) -> InboundService:
    """Build a service with trusted tenant context and lazy persistence access."""
    return InboundService(
        trusted_tenant_id=principal.tenant_id,
        uow_factory=lambda: UnitOfWork(session_factory),
        public_app_url=settings.public_app_url,
    )


@app.exception_handler(InboundTenantMismatchError)
async def inbound_tenant_mismatch_handler(
    request: Request, exc: InboundTenantMismatchError
) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(InboundProvisioningError)
async def inbound_provisioning_handler(
    request: Request, exc: InboundProvisioningError
) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(LeadTenantMismatchError)
async def lead_tenant_mismatch_handler(request: Request, exc: LeadTenantMismatchError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(LeadProvisioningError)
async def lead_provisioning_handler(request: Request, exc: LeadProvisioningError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(LeadConfigurationError)
async def lead_configuration_handler(request: Request, exc: LeadConfigurationError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(CampaignTenantMismatchError)
async def campaign_tenant_mismatch_handler(request: Request, exc: CampaignTenantMismatchError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(CampaignProvisioningError)
async def campaign_provisioning_handler(request: Request, exc: CampaignProvisioningError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(CampaignNotFoundError)
async def campaign_not_found_handler(request: Request, exc: CampaignNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(CampaignConfigurationError)
async def campaign_configuration_handler(request: Request, exc: CampaignConfigurationError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(CampaignStateError)
async def campaign_state_handler(request: Request, exc: CampaignStateError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(CampaignEligibilityError)
async def campaign_eligibility_handler(request: Request, exc: CampaignEligibilityError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(CampaignReplyTenantMismatchError)
async def campaign_reply_tenant_mismatch_handler(request: Request, exc: CampaignReplyTenantMismatchError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(CampaignReplyNotFoundError)
async def campaign_reply_not_found_handler(request: Request, exc: CampaignReplyNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/runtime", response_model=RuntimeConfigurationResponse, include_in_schema=False)
def runtime_configuration():
    """Report non-secret configuration; dependency health is checked separately."""
    return RuntimeConfigurationResponse(
        environment=settings.environment,
        deployment_region_id=settings.deployment_region_id,
        database_region_id=settings.database_region_id,
        tenant_region_routing_enabled=settings.tenant_region_routing_enabled,
    )


@app.get("/health/components", include_in_schema=False)
def component_health():
    """Report dependency and worker health without exposing host or error details."""
    result = check_components(
        session_factory=session_factory,
        control_session_factory=(control_session_factory
                                 if settings.tenant_region_routing_enabled else None),
    )
    return JSONResponse(status_code=200 if result["status"] == "healthy" else 503,
                        content=result)


def get_queue_task_service() -> QueueTaskService:
    return QueueTaskService(uow_factory=lambda: UnitOfWork(session_factory))


@app.post("/inbound/queue", response_model=QueueTaskView, status_code=202,
          tags=["queue"])
def enqueue_inbound(
    request: QueuedInboundRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=200),
    principal: AuthenticatedPrincipal = Depends(require_role("inbound_writer")),
    service: QueueTaskService = Depends(get_queue_task_service),
) -> QueueTaskView:
    if request.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=403, detail="Tenant access denied")
    return service.enqueue(principal, QueueTaskSubmission(
        domain=QueueDomain.INBOUND,
        task_name="inbound.process",
        business_id=request.business_id,
        idempotency_key=idempotency_key,
        aggregate_type="contact",
        aggregate_id=request.contact_id,
        payload={key: value for key, value in {
            "contact_id": request.contact_id, "channel": request.channel,
            "text": request.text, "contact_name": request.contact_name,
        }.items() if value is not None},
        correlation_id=uuid4().hex,
    ))


@app.exception_handler(QueueAuthorizationError)
async def queue_authorization_error_handler(request: Request, exc: QueueAuthorizationError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": "Queue operation denied"})


@app.exception_handler(QueueTaskConflict)
async def queue_conflict_handler(request: Request, exc: QueueTaskConflict) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/ready", include_in_schema=False)
def readiness():
    """Readiness probe; validates the PostgreSQL connection without exposing errors."""
    session = None
    try:
        session = session_factory()
        session.exec(text("SELECT 1")).one()
        if settings.tenant_region_routing_enabled:
            control_session = control_session_factory()
            try:
                control_session.exec(text("SELECT 1")).one()
            finally:
                control_session.close()
    except Exception:
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    finally:
        if session is not None:
            session.close()
    return {"status": "ready"}


@app.get("/metrics", response_class=PlainTextResponse, include_in_schema=False)
def metrics_endpoint(
    principal: AuthenticatedPrincipal = Depends(require_role("metrics_reader")),
) -> PlainTextResponse:
    """Prometheus scrape output; protected and free of tenant/contact labels."""
    refresh_queue_depths(session_factory)
    refresh_optimization_health(session_factory)
    refresh_outreach_outcome_unknown(session_factory)
    return PlainTextResponse(metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")

@app.post("/inbound", response_model=InboundResponse)
def inbound(
    request: InboundRequest,
    principal: AuthenticatedPrincipal = Depends(require_role("inbound_writer")),
    service: InboundService = Depends(get_inbound_service),
) -> InboundResponse:
    return InboundResponse.model_validate(service.handle(request))
