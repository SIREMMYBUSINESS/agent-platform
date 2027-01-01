"""Read-only production inventory for outreach recovery and queue health.

This checker never repairs, retries, claims, completes, or mutates work. It
requires a PostgreSQL READ ONLY transaction and emits aggregate counts only.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
import tempfile
from typing import Any

import psycopg
from psycopg.rows import dict_row

REVISION_CHAIN = [
    "0029_single_worker_heartbeat",
    "0030_tenant_db_route",
    "0031_voice_number_routes",
    "0032_workspace_identity_magic_links",
    "0033_business_voice_rate_limits",
    "0034_workspace_staff_mappings",
    "0035_message_sent_by_staff",
    "0036_nullable_event_log_conversation",
    "0037_booking_slot_overlap_protection",
    "0038_staff_availability_and_holidays",
    "0039_voice_transcription_consent_and_call_capture",
    "0040_voice_call_booking_turns",
    "0041_tenant_directory_audit",
    "0042_tenant_default_business",
    "0043_outreach_provider_outcomes",
    "0044_outreach_delivery_leases",
    "0045_public_demo_chat",
    "0046_redundant_index_cleanup",
]
RECOVERY_REVISION = "0044_outreach_delivery_leases"

REQUIRED_COLUMNS = {
    "outreach_messages": {
        "id", "status", "attempts", "provider_call_started_at",
        "delivery_lease_expires_at", "provider_status", "provider_message_id",
        "updated_at",
    },
    "outreach_delivery_attempts": {
        "id", "tenant_id", "business_id", "message_id", "attempt_number",
        "call_started_at", "finished_at", "outcome", "provider_message_id",
        "http_status", "error_code", "retry_after_seconds", "created_at",
    },
    "queue_task_records": {
        "id", "domain", "status", "attempts", "max_attempts",
        "available_at", "started_at", "created_at", "completed_at",
    },
    "worker_heartbeats": {
        "worker_id", "region_id", "status", "started_at", "heartbeat_at",
    },
}


def _columns_by_table(cursor, schema: str) -> dict[str, set[str]]:
    cursor.execute(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = %s
          AND table_name = ANY(%s)
        ORDER BY table_name, ordinal_position
        """,
        (schema, list(REQUIRED_COLUMNS)),
    )
    result: dict[str, set[str]] = {}
    for row in cursor.fetchall():
        result.setdefault(row["table_name"], set()).add(row["column_name"])
    return result


def _constraint_contract(cursor, schema: str) -> dict[str, Any]:
    cursor.execute(
        """
        SELECT c.conname, c.contype, c.convalidated,
               pg_get_constraintdef(c.oid) AS definition
        FROM pg_constraint AS c
        JOIN pg_class AS t ON t.oid = c.conrelid
        JOIN pg_namespace AS n ON n.oid = t.relnamespace
        WHERE n.nspname = %s
          AND t.relname IN ('outreach_messages', 'outreach_delivery_attempts')
        ORDER BY c.conname
        """,
        (schema,),
    )
    constraints = {row["conname"]: row for row in cursor.fetchall()}

    status = constraints.get("ck_outreach_messages_status")
    attempt_outcome = constraints.get("ck_outreach_delivery_attempts_outcome")
    attempt_number = constraints.get("ck_outreach_delivery_attempts_number")
    attempt_unique = constraints.get("uq_outreach_delivery_attempts_number")

    checks = {
        "message_status_allows_outcome_unknown": bool(
            status and status["contype"] == "c" and status["convalidated"]
            and "outcome_unknown" in status["definition"]
        ),
        "attempt_outcome_contract": bool(
            attempt_outcome and attempt_outcome["contype"] == "c"
            and attempt_outcome["convalidated"]
            and all(value in attempt_outcome["definition"] for value in (
                "claimed", "accepted", "definite_failure", "retryable",
                "outcome_unknown", "not_started",
            ))
        ),
        "attempt_number_positive": bool(
            attempt_number and attempt_number["contype"] == "c"
            and attempt_number["convalidated"]
            and "attempt_number >= 1" in attempt_number["definition"]
        ),
        "unique_message_attempt_number": bool(
            attempt_unique and attempt_unique["contype"] == "u"
            and attempt_unique["convalidated"]
            and "message_id" in attempt_unique["definition"]
            and "attempt_number" in attempt_unique["definition"]
        ),
    }
    return {"checks": checks, "constraints_found": sorted(constraints)}


def _status_counts(cursor, table: str, column: str) -> dict[str, int]:
    # Identifiers are selected only from constants in this module.
    cursor.execute(f'SELECT "{column}" AS state, COUNT(*) AS count FROM "{table}" GROUP BY "{column}" ORDER BY "{column}"')
    return {row["state"]: int(row["count"]) for row in cursor.fetchall()}


def classify_report(report: dict[str, Any]) -> str:
    """Classify evidence only; this function never initiates recovery actions."""
    if not report["schema_contract"]["ok"] or not report["revision_contract"]["ok"]:
        return "BLOCKED_SCHEMA"
    if not report["worker"]["fresh_and_identified"]:
        return "WORKER_UNHEALTHY"
    ambiguous = report["ambiguous_provider_outcomes"]
    if (
        any(ambiguous.values())
        or report["queue"]["stale_running_tasks"] > 0
        or report["queue"]["status_counts"].get("dead_letter", 0) > 0
    ):
        return "REVIEW_REQUIRED"
    if report["queue"]["retryable_tasks"] > 0 or report["queue"]["due_waiting_tasks"] > 0:
        return "WORK_PENDING"
    return "HEALTHY_NO_AMBIGUOUS_WORK"


def report_exit_code(report: dict[str, Any]) -> int:
    """Only a fully healthy, ambiguity-free inventory is a successful run."""
    return 0 if report.get("overall_status") == "HEALTHY_NO_AMBIGUOUS_WORK" else 2


def collect_report(
    cursor,
    *,
    expected_worker_id: str,
    expected_region_id: str | None,
    heartbeat_max_age_seconds: int = 45,
    queue_stale_seconds: int = 120,
) -> dict[str, Any]:
    """Collect an aggregate snapshot using SELECTs in the caller's read-only txn."""
    cursor.execute(
        "SELECT current_database() AS database, current_user AS role, "
        "current_schema() AS schema, current_setting('server_version') AS server_version, "
        "transaction_timestamp() AS observed_at"
    )
    identity = cursor.fetchone()
    schema = identity["schema"]

    cursor.execute("SELECT current_setting('transaction_read_only') AS read_only")
    read_only = cursor.fetchone()["read_only"] == "on"
    if not read_only:
        raise RuntimeError("database transaction is not READ ONLY; refusing to inspect production")

    cursor.execute(
        """
        SELECT 1
        FROM information_schema.tables t
        JOIN information_schema.columns c
          ON c.table_schema = t.table_schema AND c.table_name = t.table_name
        WHERE t.table_schema = %s AND t.table_name = 'alembic_version'
          AND c.column_name = 'version_num'
        """,
        (schema,),
    )
    ledger_exists = cursor.fetchone() is not None
    revisions: list[str] = []
    if ledger_exists:
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        revisions = [row["version_num"] for row in cursor.fetchall()]

    columns = _columns_by_table(cursor, schema)
    missing_columns = {
        table: sorted(required - columns.get(table, set()))
        for table, required in REQUIRED_COLUMNS.items()
        if required - columns.get(table, set())
    }
    contract_checks = _constraint_contract(cursor, schema) if (
        "outreach_messages" in columns and "outreach_delivery_attempts" in columns
    ) else {"checks": {
        "message_status_allows_outcome_unknown": False,
        "attempt_outcome_contract": False,
        "attempt_number_positive": False,
        "unique_message_attempt_number": False,
    }, "constraints_found": []}
    schema_ok = not missing_columns and all(contract_checks["checks"].values())

    revision_is_single = len(revisions) == 1
    revision = revisions[0] if revision_is_single else None
    revision_is_known = revision in REVISION_CHAIN
    revision_after_recovery = bool(
        revision_is_single and revision_is_known
        and REVISION_CHAIN.index(revision) >= REVISION_CHAIN.index(RECOVERY_REVISION)
    )
    revision_contract_ok = ledger_exists and revision_is_single and revision_after_recovery

    worker: dict[str, Any] = {
        "expected_worker_id": expected_worker_id or None,
        "expected_region_id": expected_region_id,
        "heartbeat_max_age_seconds": heartbeat_max_age_seconds,
        "record": None,
        "fresh_and_identified": False,
    }
    if not ({"worker_id", "region_id", "status", "heartbeat_at"} - columns.get("worker_heartbeats", set())):
        cursor.execute(
            """
            SELECT worker_id, region_id, status, started_at, heartbeat_at,
                   EXTRACT(EPOCH FROM (transaction_timestamp() - heartbeat_at))::bigint
                       AS age_seconds
            FROM worker_heartbeats
            WHERE worker_id = %s
            """,
            (expected_worker_id,),
        )
        row = cursor.fetchone() if expected_worker_id else None
        if row:
            fresh = 0 <= int(row["age_seconds"]) <= heartbeat_max_age_seconds
            identity_matches = (
                row["worker_id"] == expected_worker_id
                and (expected_region_id is None or row["region_id"] == expected_region_id)
            )
            worker["record"] = {
                "worker_id": row["worker_id"],
                "region_id": row["region_id"],
                "status": row["status"],
                "started_at": row["started_at"].isoformat(),
                "heartbeat_at": row["heartbeat_at"].isoformat(),
                "age_seconds": int(row["age_seconds"]),
                "fresh": fresh,
                "identity_matches": identity_matches,
            }
            worker["fresh_and_identified"] = (
                fresh and identity_matches and row["status"] == "running"
            )

    queue: dict[str, Any] = {
        "status_counts": {},
        "domain_status_counts": {},
        "stale_running_tasks": 0,
        "retryable_tasks": 0,
        "due_waiting_tasks": 0,
        "stale_running_threshold_seconds": queue_stale_seconds,
    }
    queue_required = {"status", "domain", "attempts", "max_attempts", "available_at", "started_at"}
    if not (queue_required - columns.get("queue_task_records", set())):
        queue["status_counts"] = _status_counts(cursor, "queue_task_records", "status")
        cursor.execute(
            """
            SELECT domain, status, COUNT(*) AS count
            FROM queue_task_records
            GROUP BY domain, status ORDER BY domain, status
            """
        )
        queue["domain_status_counts"] = {
            f'{row["domain"]}:{row["status"]}': int(row["count"])
            for row in cursor.fetchall()
        }
        cursor.execute(
            """
            SELECT
              COUNT(*) FILTER (
                WHERE status = 'running'
                  AND (started_at IS NULL OR started_at < transaction_timestamp() - (%s * INTERVAL '1 second'))
              ) AS stale_running,
              COUNT(*) FILTER (
                WHERE status = 'retrying' AND attempts < max_attempts
              ) AS retryable,
              COUNT(*) FILTER (
                WHERE status IN ('pending', 'queued')
                  AND available_at <= transaction_timestamp()
              ) AS due_waiting
            FROM queue_task_records
            """,
            (queue_stale_seconds,),
        )
        row = cursor.fetchone()
        queue["stale_running_tasks"] = int(row["stale_running"])
        queue["retryable_tasks"] = int(row["retryable"])
        queue["due_waiting_tasks"] = int(row["due_waiting"])

    outreach: dict[str, Any] = {"message_status_counts": {}, "attempt_outcome_counts": {}}
    ambiguous = {
        "messages_outcome_unknown": 0,
        "messages_sending_after_provider_call_start": 0,
        "messages_sending_with_expired_lease_and_no_call_start": 0,
        "messages_sending_with_expired_lease_after_call_start": 0,
        "attempts_outcome_unknown": 0,
        "attempts_claimed_with_call_started_but_unfinished": 0,
    }
    message_required = REQUIRED_COLUMNS["outreach_messages"]
    if not (message_required - columns.get("outreach_messages", set())):
        outreach["message_status_counts"] = _status_counts(cursor, "outreach_messages", "status")
        cursor.execute(
            """
            SELECT
              COUNT(*) FILTER (WHERE status = 'outcome_unknown') AS outcome_unknown,
              COUNT(*) FILTER (
                WHERE status = 'sending' AND provider_call_started_at IS NOT NULL
              ) AS sending_after_call_start,
              COUNT(*) FILTER (
                WHERE status = 'sending'
                  AND provider_call_started_at IS NULL
                  AND delivery_lease_expires_at < transaction_timestamp()
              ) AS expired_lease_without_call_start,
              COUNT(*) FILTER (
                WHERE status = 'sending'
                  AND provider_call_started_at IS NOT NULL
                  AND delivery_lease_expires_at < transaction_timestamp()
              ) AS expired_lease_after_call_start
            FROM outreach_messages
            """
        )
        row = cursor.fetchone()
        ambiguous["messages_outcome_unknown"] = int(row["outcome_unknown"])
        ambiguous["messages_sending_after_provider_call_start"] = int(row["sending_after_call_start"])
        ambiguous["messages_sending_with_expired_lease_and_no_call_start"] = int(row["expired_lease_without_call_start"])
        ambiguous["messages_sending_with_expired_lease_after_call_start"] = int(row["expired_lease_after_call_start"])

    attempt_required = REQUIRED_COLUMNS["outreach_delivery_attempts"]
    if not (attempt_required - columns.get("outreach_delivery_attempts", set())):
        outreach["attempt_outcome_counts"] = _status_counts(
            cursor, "outreach_delivery_attempts", "outcome"
        )
        cursor.execute(
            """
            SELECT
              COUNT(*) FILTER (WHERE outcome = 'outcome_unknown') AS outcome_unknown,
              COUNT(*) FILTER (
                WHERE outcome = 'claimed'
                  AND call_started_at IS NOT NULL
                  AND finished_at IS NULL
              ) AS claimed_call_started_unfinished
            FROM outreach_delivery_attempts
            """
        )
        row = cursor.fetchone()
        ambiguous["attempts_outcome_unknown"] = int(row["outcome_unknown"])
        ambiguous["attempts_claimed_with_call_started_but_unfinished"] = int(row["claimed_call_started_unfinished"])

    report = {
        "observed_at": identity["observed_at"].isoformat(),
        "database": identity["database"],
        "role": identity["role"],
        "schema": schema,
        "server_version": identity["server_version"],
        "read_only": read_only,
        "alembic": {
            "ledger_exists": ledger_exists,
            "revisions": revisions,
            "exact_revision": revision,
        },
        "revision_contract": {
            "ok": revision_contract_ok,
            "known_linear_chain_revision": revision_is_known,
            "at_or_after_0044": revision_after_recovery,
            "expected_recovery_revision": RECOVERY_REVISION,
        },
        "schema_contract": {
            "ok": schema_ok,
            "missing_columns": missing_columns,
            "checks": contract_checks["checks"],
            "constraints_found": contract_checks["constraints_found"],
        },
        "worker": worker,
        "queue": queue,
        "outreach": outreach,
        "ambiguous_provider_outcomes": ambiguous,
        "actions_taken": [],
    }
    report["overall_status"] = classify_report(report)
    return report


def _prepare_tls() -> str:
    encoded = os.environ.get("DATABASE_SSL_ROOT_CERT_B64", "").strip()
    if not encoded:
        raise RuntimeError("DATABASE_SSL_ROOT_CERT_B64 is required")
    try:
        certificate = base64.b64decode(encoded, validate=True)
        if b"-----BEGIN CERTIFICATE-----" not in certificate:
            raise ValueError
    except (ValueError, binascii.Error):
        raise RuntimeError("DATABASE_SSL_ROOT_CERT_B64 is invalid") from None
    fd, path = tempfile.mkstemp(prefix="recovery-preflight-", suffix=".crt")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as target:
            target.write(certificate)
        os.chmod(path, 0o400)
    except Exception:
        Path(path).unlink(missing_ok=True)
        raise
    return path


def main() -> int:
    report: dict[str, Any] | None = None
    cert_path: str | None = None
    try:
        database_url = os.environ.get("DATABASE_URL", "").strip()
        if not database_url:
            raise RuntimeError("DATABASE_URL is required")
        if database_url.startswith("postgresql+psycopg://"):
            database_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        cert_path = _prepare_tls()
        expected_worker_id = os.environ.get("EXPECTED_WORKER_ID", "").strip()
        expected_region_id = os.environ.get("EXPECTED_DATABASE_REGION_ID", "").strip() or None
        heartbeat_max_age = int(os.environ.get("WORKER_HEARTBEAT_MAX_AGE_SECONDS", "45"))
        queue_stale_seconds = int(os.environ.get("QUEUE_STALE_RUNNING_SECONDS", "120"))
        if not 5 <= heartbeat_max_age <= 300 or not 30 <= queue_stale_seconds <= 3600:
            raise RuntimeError("configured freshness thresholds are outside safe bounds")

        with psycopg.connect(
            database_url, sslmode="verify-full", sslrootcert=cert_path,
            connect_timeout=10, application_name="production-recovery-read-only-preflight",
            row_factory=dict_row,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute("SET LOCAL statement_timeout = '20s'")
                report = collect_report(
                    cursor,
                    expected_worker_id=expected_worker_id,
                    expected_region_id=expected_region_id,
                    heartbeat_max_age_seconds=heartbeat_max_age,
                    queue_stale_seconds=queue_stale_seconds,
                )
            connection.rollback()
        print(json.dumps(report, indent=2, sort_keys=True))
        print(f"PRODUCTION_RECOVERY_PREFLIGHT={report['overall_status']}")
        return report_exit_code(report)
    except Exception as exc:
        # Never print connection strings, credentials, or arbitrary SQL errors.
        safe = {
            "overall_status": "PREFLIGHT_ERROR",
            "error_type": type(exc).__name__,
            "actions_taken": [],
            "read_only": False,
        }
        print(json.dumps(safe, indent=2, sort_keys=True))
        print("PRODUCTION_RECOVERY_PREFLIGHT=PREFLIGHT_ERROR", flush=True)
        return 1
    finally:
        if cert_path:
            Path(cert_path).unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
