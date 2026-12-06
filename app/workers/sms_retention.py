"""Tenant/business-scoped retention for unmatched inbound SMS events.

The command is safe by default: it reports eligible rows and performs no writes.
Use --execute only after reviewing the dry-run result.
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from typing import Callable

from sqlmodel import select

from app.persistence.models import ProviderWebhookEvent
from app.persistence.session import session_factory
from app.persistence.unit_of_work import UnitOfWork

RETENTION_DAYS = 30
EVENT_TYPE = "sms.unmatched_sender"
REDACTION_EVENT_TYPE = "sms.unmatched_sender.redaction"
SENDER_FIELDS = ("From", "from_hmac_sha256", "MessageSid")


def _scope_value(name: str, value: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} is required")
    value = value.strip()
    if not value or len(value) > 160 or any(char.isspace() for char in value):
        raise ValueError(f"{name} must be a non-empty identifier of at most 160 characters")
    return value


def redact_unmatched_sender_events(
    *,
    tenant_id: str,
    business_id: str,
    dry_run: bool = True,
    now: datetime | None = None,
    session_factory_override: Callable = session_factory,
) -> dict[str, int | str]:
    """Redact sender identifiers from in-scope events older than 30 days.

    Raw From, the HMAC pseudonym, and the provider MessageSid are removed after
    the retention cutoff. The old MessageSid idempotency key is replaced with
    an opaque row-derived key; body_length and event status are retained. The
    only audit payload written is an aggregate count.
    """
    tenant_id = _scope_value("tenant_id", tenant_id)
    business_id = _scope_value("business_id", business_id)
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    current_time = current_time.astimezone(UTC)
    cutoff = current_time - timedelta(days=RETENTION_DAYS)

    with UnitOfWork(session_factory_override) as uow:
        statement = (
            select(ProviderWebhookEvent)
            .where(
                ProviderWebhookEvent.tenant_id == tenant_id,
                ProviderWebhookEvent.business_id == business_id,
                ProviderWebhookEvent.provider == "twilio",
                ProviderWebhookEvent.event_type == EVENT_TYPE,
                ProviderWebhookEvent.created_at < cutoff,
            )
            .order_by(ProviderWebhookEvent.created_at, ProviderWebhookEvent.id)
            .with_for_update(skip_locked=True)
        )
        rows = list(uow.session.exec(statement).all())
        eligible = [
            row for row in rows
            if (any(field in (row.payload or {}) for field in SENDER_FIELDS)
                or not row.event_key.startswith("redacted:"))
        ]

        if not dry_run and eligible:
            for row in eligible:
                payload = dict(row.payload or {})
                for field in SENDER_FIELDS:
                    payload.pop(field, None)
                row.payload = payload
                row.event_key = f"redacted:{row.id}"
                uow.session.add(row)

            # This event intentionally contains only an aggregate count. It
            # never includes sender values, digests, MessageSids, or row IDs.
            uow.events.add(
                tenant_id=tenant_id,
                business_id=business_id,
                conversation_id=None,
                event_type=REDACTION_EVENT_TYPE,
                payload={"redacted_event_count": len(eligible)},
                source="sms_retention",
            )

    return {
        "mode": "dry-run" if dry_run else "execute",
        "retention_days": RETENTION_DAYS,
        "eligible_events": len(eligible),
        "redacted_events": 0 if dry_run else len(eligible),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--business-id", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Report only (the default).")
    mode.add_argument("--execute", action="store_true", help="Permanently redact eligible sender identifiers.")
    args = parser.parse_args(argv)

    try:
        result = redact_unmatched_sender_events(
            tenant_id=args.tenant_id,
            business_id=args.business_id,
            dry_run=not args.execute,
        )
    except (ValueError, RuntimeError):
        parser.exit(2, "SMS retention failed; details withheld to avoid exposing data or connection information.\n")

    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
