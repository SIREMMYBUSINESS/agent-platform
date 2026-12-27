"""Fail-closed global gate for new outreach-producing operations."""
from __future__ import annotations

from app.config import settings


class OutreachSubmissionsPaused(RuntimeError):
    """New outreach work is globally paused for an operational window."""


def submissions_enabled() -> bool:
    """Return the single process-wide switch; missing configuration defaults off."""
    return settings.outreach_submissions_enabled is True


def require_outreach_submissions_enabled() -> None:
    """Reject new outreach work while preserving reads and delivery callbacks."""
    if not submissions_enabled():
        raise OutreachSubmissionsPaused("Outreach submissions are temporarily paused")


def is_outreach_producer_request(method: str, path: str) -> bool:
    """Classify HTTP write paths that can create, activate, enroll, or enqueue work."""
    verb = method.upper()
    normalized = path.rstrip("/") or "/"
    if verb not in {"POST", "PUT", "PATCH", "DELETE"}:
        return False
    if (normalized == "/campaigns" or normalized.startswith("/campaigns/")):
        # Pause/archive and provider/operator delivery-state callbacks do not
        # create new work and must remain available during the maintenance gate.
        if normalized.endswith(("/pause", "/archive", "/delivered", "/failed")):
            return False
        return True
    if normalized == "/voice/calls":
        return True
    if "/conversations/" in normalized and normalized.endswith("/sms"):
        return True
    if normalized.endswith("/vertical-outreach/enroll-overdue"):
        return True
    return False
