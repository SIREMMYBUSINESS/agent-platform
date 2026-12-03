"""Tenant-scoped campaign metrics backed by persisted runs, replies, and events."""
from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from app.services.reply_service import CampaignReplyNotFoundError
from app.services.campaign_service import CampaignConfigurationError
from app.services.business_scope import (
    BusinessScopeConfigurationError, BusinessScopeNotFoundError, resolve_tenant_business,
)


class CampaignAnalyticsService:
    def __init__(self, *, trusted_tenant_id: str, trusted_business_id: str | None,
                 uow_factory: Callable) -> None:
        self._tenant_id = trusted_tenant_id
        self._business_id = trusted_business_id.strip() if trusted_business_id else None
        self._uow_factory = uow_factory

    def get(self, campaign_id: UUID) -> dict:
        with self._uow_factory() as uow:
            try:
                business_id = resolve_tenant_business(
                    uow, tenant_id=self._tenant_id, operation="campaign_analytics", legacy_business_id=self._business_id,
                ).id
            except BusinessScopeNotFoundError as exc:
                raise CampaignReplyNotFoundError(str(exc)) from exc
            except BusinessScopeConfigurationError as exc:
                raise CampaignConfigurationError(str(exc)) from exc
            result = uow.campaign_analytics.aggregate(
                tenant_id=self._tenant_id, business_id=business_id,
                campaign_id=campaign_id,
            )
            if result is None:
                raise CampaignReplyNotFoundError("campaign not found")
            return result

    def business_funnel(self, *, business_id: str, roles: tuple[str, ...]) -> dict:
        if "workflow_executor" not in roles and "campaign_reader" not in roles:
            raise PermissionError("business funnel access denied")
        with self._uow_factory() as uow:
            try:
                default_business_id = resolve_tenant_business(
                    uow, tenant_id=self._tenant_id, operation="business_funnel", legacy_business_id=self._business_id,
                ).id
            except BusinessScopeNotFoundError as exc:
                raise CampaignReplyNotFoundError(str(exc)) from exc
            except BusinessScopeConfigurationError as exc:
                raise CampaignConfigurationError(str(exc)) from exc
            if business_id != default_business_id:
                raise CampaignReplyNotFoundError("business not found")
            result = uow.campaign_analytics.aggregate_business_funnel(
                tenant_id=self._tenant_id, business_id=default_business_id,
            )
            if result is None:
                raise CampaignReplyNotFoundError("business not found")
            return result


__all__ = ["CampaignAnalyticsService"]
