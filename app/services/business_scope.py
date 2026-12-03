"""Trusted tenant-to-business selection shared by business-scoped services."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class BusinessScopeNotFoundError(Exception):
    """The authenticated tenant has no business available for this operation."""


class BusinessScopeConfigurationError(Exception):
    """A tenant has multiple businesses but no explicit default selection."""


def resolve_tenant_business(
    uow: Any,
    *,
    tenant_id: str,
    legacy_business_id: str | None = None,
):
    """Resolve a tenant's default business without accepting request-supplied scope.

    An explicit tenant default always wins. During the one-release compatibility
    window, LEAD_BUSINESS_ID is accepted only when the tenant has exactly one
    business and the configured ID equals that sole tenant-owned business. It
    is never allowed to select one business from an ambiguous multi-business
    tenant. A sole business is itself unambiguous and remains usable for newly
    provisioned tenants before their default is administratively set.
    """
    tenant = uow.tenants.get(tenant_id=tenant_id)
    if tenant is None:
        raise BusinessScopeNotFoundError("tenant is not provisioned")

    default_business_id = getattr(tenant, "default_business_id", None)
    if default_business_id:
        business = uow.businesses.get(
            tenant_id=tenant_id, business_id=default_business_id,
        )
        if business is None:
            # The composite FK should make this impossible; retain the runtime
            # check so corrupt or pre-migration databases still fail closed.
            raise BusinessScopeConfigurationError(
                "the tenant's configured default business is unavailable"
            )
        return business

    businesses = uow.businesses.list_for_tenant(tenant_id=tenant_id)
    if not businesses:
        raise BusinessScopeNotFoundError(
            "business is not provisioned for the authenticated tenant"
        )
    if len(businesses) > 1:
        raise BusinessScopeConfigurationError(
            "multiple businesses exist for the authenticated tenant; configure a default business"
        )

    business = businesses[0]
    if legacy_business_id and legacy_business_id.strip() == business.id:
        logger.warning(
            "tenant_business_scope_legacy_fallback_used tenant_id=%s business_id=%s",
            tenant_id,
            business.id,
        )
    return business


__all__ = [
    "BusinessScopeConfigurationError",
    "BusinessScopeNotFoundError",
    "resolve_tenant_business",
]
