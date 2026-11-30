"""Owner/admin-only staff schedules, time off, and business holiday APIs."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from app.auth.dependencies import get_auth_uow_factory, get_authenticated_principal
from app.persistence.session import session_factory
from app.persistence.unit_of_work import UnitOfWork
from app.security import AuthenticatedPrincipal
from app.services.staff_availability_admin_service import (
    StaffAvailabilityAdminConflict,
    StaffAvailabilityAdminNotFound,
    StaffAvailabilityAdminService,
)
from app.services.workspace_staff_mapping_service import workspace_user_id_from_principal
from app.staff_availability_schemas import (
    StaffAvailabilityBusinessesResponse,
    BusinessHolidayCreateRequest,
    BusinessHolidayListResponse,
    BusinessHolidayView,
    StaffAvailabilityListResponse,
    StaffAvailabilityUpdateRequest,
    StaffAvailabilityView,
    StaffTimeOffCreateRequest,
    StaffTimeOffListResponse,
    StaffTimeOffView,
)


router = APIRouter(tags=["staff-availability-admin"])


def get_staff_availability_admin_service() -> StaffAvailabilityAdminService:
    return StaffAvailabilityAdminService(uow_factory=lambda: UnitOfWork(session_factory))


def _authorize_owner_or_admin(
    principal: AuthenticatedPrincipal,
    identity_uow_factory,
) -> UUID:
    # API keys are never treated as workspace users. Elevated access is an
    # explicit, tenant-scoped permission provisioned on the key's grant.
    if principal.auth_source == "api_key" and "staff_availability_admin" in principal.roles:
        try:
            return UUID(principal.principal_id)
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(403, "Staff availability admin permission is not valid for this API key") from None
    actor_id = workspace_user_id_from_principal(principal)
    if actor_id is None:
        raise HTTPException(403, "Workspace owner or admin access is required")
    with identity_uow_factory() as identity_uow:
        actor = identity_uow.workspace_identity.get_user(actor_id)
        membership = identity_uow.workspace_identity.get_membership_for_user_tenant(
            user_id=actor_id, tenant_id=principal.tenant_id,
        )
        if (
            actor is None or actor.status != "active" or actor.email_verified_at is None
            or membership is None or membership.role not in {"owner", "admin"}
        ):
            raise HTTPException(403, "Workspace owner or admin access is required")
    return actor_id


def _not_found() -> None:
    raise HTTPException(404, "Business, staff, or availability record not found")


@router.get(
    "/staff-availability/businesses",
    response_model=StaffAvailabilityBusinessesResponse,
)
def list_staff_availability_businesses(
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    _authorize_owner_or_admin(principal, identity_uow_factory)
    return {"items": service.list_businesses(tenant_id=principal.tenant_id)}


@router.get(
    "/businesses/{business_id}/staff-availability",
    response_model=StaffAvailabilityListResponse,
)
def list_staff_availability(
    business_id: str,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        return {"items": service.list_staff_availability(
            tenant_id=principal.tenant_id, business_id=business_id,
        )}
    except StaffAvailabilityAdminNotFound:
        _not_found()


@router.put(
    "/businesses/{business_id}/staff/{staff_id}/availability",
    response_model=StaffAvailabilityView,
)
def update_staff_availability(
    business_id: str,
    staff_id: UUID,
    request: StaffAvailabilityUpdateRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    actor_id = _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        return service.update_staff_availability(
            tenant_id=principal.tenant_id, business_id=business_id,
            staff_id=staff_id, schedule_mode=request.schedule_mode,
            weekly_schedule=[item.model_dump() for item in request.weekly_schedule],
            actor_id=actor_id, actor_type=("api_key" if principal.auth_source == "api_key" else "workspace_user"),
        )
    except StaffAvailabilityAdminNotFound:
        _not_found()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get(
    "/businesses/{business_id}/staff/{staff_id}/time-off",
    response_model=StaffTimeOffListResponse,
)
def list_staff_time_off(
    business_id: str,
    staff_id: UUID,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        return {"items": service.list_time_off(
            tenant_id=principal.tenant_id, business_id=business_id, staff_id=staff_id,
        )}
    except StaffAvailabilityAdminNotFound:
        _not_found()


@router.post(
    "/businesses/{business_id}/staff/{staff_id}/time-off",
    response_model=StaffTimeOffView,
    status_code=201,
)
def create_staff_time_off(
    business_id: str,
    staff_id: UUID,
    request: StaffTimeOffCreateRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    actor_id = _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        return service.create_time_off(
            tenant_id=principal.tenant_id, business_id=business_id, staff_id=staff_id,
            starts_at=request.starts_at, ends_at=request.ends_at,
            reason=request.reason, actor_id=actor_id, actor_type=("api_key" if principal.auth_source == "api_key" else "workspace_user"),
        )
    except StaffAvailabilityAdminNotFound:
        _not_found()
    except StaffAvailabilityAdminConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.delete(
    "/businesses/{business_id}/staff/{staff_id}/time-off/{time_off_id}",
    status_code=204,
)
def delete_staff_time_off(
    business_id: str,
    staff_id: UUID,
    time_off_id: UUID,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    actor_id = _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        service.delete_time_off(
            tenant_id=principal.tenant_id, business_id=business_id, staff_id=staff_id,
            time_off_id=time_off_id, actor_id=actor_id, actor_type=("api_key" if principal.auth_source == "api_key" else "workspace_user"),
        )
    except StaffAvailabilityAdminNotFound:
        _not_found()
    return Response(status_code=204)


@router.get(
    "/businesses/{business_id}/holidays",
    response_model=BusinessHolidayListResponse,
)
def list_business_holidays(
    business_id: str,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        return {"items": service.list_holidays(
            tenant_id=principal.tenant_id, business_id=business_id,
        )}
    except StaffAvailabilityAdminNotFound:
        _not_found()


@router.post(
    "/businesses/{business_id}/holidays",
    response_model=BusinessHolidayView,
    status_code=201,
)
def create_business_holiday(
    business_id: str,
    request: BusinessHolidayCreateRequest,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    actor_id = _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        return service.create_holiday(
            tenant_id=principal.tenant_id, business_id=business_id,
            holiday_date=request.holiday_date, name=request.name, actor_id=actor_id, actor_type=("api_key" if principal.auth_source == "api_key" else "workspace_user"),
        )
    except StaffAvailabilityAdminNotFound:
        _not_found()
    except StaffAvailabilityAdminConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.delete(
    "/businesses/{business_id}/holidays/{holiday_id}",
    status_code=204,
)
def delete_business_holiday(
    business_id: str,
    holiday_id: UUID,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    identity_uow_factory=Depends(get_auth_uow_factory),
    service: StaffAvailabilityAdminService = Depends(get_staff_availability_admin_service),
):
    actor_id = _authorize_owner_or_admin(principal, identity_uow_factory)
    try:
        service.delete_holiday(
            tenant_id=principal.tenant_id, business_id=business_id,
            holiday_id=holiday_id, actor_id=actor_id, actor_type=("api_key" if principal.auth_source == "api_key" else "workspace_user"),
        )
    except StaffAvailabilityAdminNotFound:
        _not_found()
    return Response(status_code=204)
