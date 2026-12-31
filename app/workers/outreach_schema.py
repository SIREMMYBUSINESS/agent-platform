"""Fail-closed schema contract for the production outreach recovery worker."""

from __future__ import annotations

from sqlalchemy import inspect


_REQUIRED_COLUMNS = {
    "outreach_messages": {
        "id",
        "status",
        "attempts",
        "provider_call_started_at",
        "delivery_lease_expires_at",
        "provider_status",
        "provider_message_id",
        "updated_at",
    },
    "outreach_delivery_attempts": {
        "id",
        "tenant_id",
        "business_id",
        "message_id",
        "attempt_number",
        "call_started_at",
        "finished_at",
        "outcome",
        "provider_message_id",
        "http_status",
        "error_code",
        "retry_after_seconds",
        "created_at",
    },
}


def validate_outreach_recovery_schema(bind) -> None:
    """Raise before worker startup if the database cannot safely run recovery."""
    inspector = inspect(bind)
    failures: list[str] = []
    tables = set(inspector.get_table_names())

    for table, required in _REQUIRED_COLUMNS.items():
        if table not in tables:
            failures.append(f"missing table {table}")
            continue
        present = {column["name"] for column in inspector.get_columns(table)}
        missing = sorted(required - present)
        if missing:
            failures.append(f"{table} missing columns: {', '.join(missing)}")

    if "outreach_messages" in tables:
        checks = inspector.get_check_constraints("outreach_messages")
        status_check = next(
            (item for item in checks if item.get("name") == "ck_outreach_messages_status"),
            None,
        )
        if status_check is None or "outcome_unknown" not in (status_check.get("sqltext") or ""):
            failures.append("outreach_messages missing validated outcome_unknown status constraint")

    if "outreach_delivery_attempts" in tables:
        uniques = inspector.get_unique_constraints("outreach_delivery_attempts")
        if not any(
            item.get("name") == "uq_outreach_delivery_attempts_number"
            and set(item.get("column_names") or ()) == {"message_id", "attempt_number"}
            for item in uniques
        ):
            failures.append(
                "outreach_delivery_attempts missing unique (message_id, attempt_number) constraint"
            )

    if failures:
        raise RuntimeError(
            "outreach recovery schema is incompatible; apply and verify migrations "
            "0043_outreach_provider_outcomes and 0044_outreach_delivery_leases "
            "through the separately approved production migration process: "
            + "; ".join(failures)
        )


__all__ = ["validate_outreach_recovery_schema"]
