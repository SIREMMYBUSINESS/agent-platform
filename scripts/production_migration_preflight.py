"""Read-only, fail-closed preflight for the 0029 -> 0046 production migration chain.

This checker performs SELECTs only, inside a PostgreSQL READ ONLY transaction.
It validates the exact starting revision, checks migration-specific data hazards,
and rejects schema drift that would make the ordered migration chain unsafe.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

APP_CONFIG_SPEC = importlib.util.find_spec("app.config")
if APP_CONFIG_SPEC is None or APP_CONFIG_SPEC.origin is None:
    raise RuntimeError("Could not resolve app.config to a source file.")
APP_CONFIG_PATH = Path(APP_CONFIG_SPEC.origin).resolve()
if not APP_CONFIG_PATH.is_relative_to(REPOSITORY_ROOT):
    raise RuntimeError(
        "Preflight resolved app.config outside the checked-out repository: "
        f"{APP_CONFIG_PATH}"
    )

import psycopg
from app.config import settings
from scripts.production_migration_chain import verify_migration_chain


EXPECTED_DATABASE = "railway"
EXPECTED_ROLE = "postgres"
EXPECTED_SCHEMA = "public"
EXPECTED_REVISION = "0029_single_worker_heartbeat"

REQUIRED_TABLES = (
    "alembic_version",
    "tenants",
    "businesses",
    "appointment_slots",
    "event_logs",
    "staff",
    "messages",
    "outreach_messages",
    "contact_channel_consents",
)

# These objects are introduced by migrations 0030-0045. Their presence while
# alembic_version is still 0029 indicates manual/partial schema drift.
FUTURE_TABLES = (
    "tenant_database_assignments",
    "voice_number_routes",
    "workspace_users",
    "tenant_memberships",
    "magic_link_challenges",
    "auth_login_tickets",
    "workspace_sessions",
    "workspace_staff_mappings",
    "workspace_staff_mapping_events",
    "staff_weekly_schedules",
    "staff_time_off",
    "business_holidays",
    "voice_transcription_consents",
    "voice_call_captures",
    "voice_call_turns",
    "tenant_database_assignment_audits",
    "outreach_delivery_attempts",
    "public_demo_sessions",
    "public_demo_messages",
    "public_demo_rate_limits",
)

FUTURE_COLUMNS = (
    "businesses.voice_calls_per_minute",       # 0033
    "messages.sent_by_staff_id",               # 0035
    "appointment_slots.buffer_before_minutes", # 0037
    "appointment_slots.buffer_after_minutes",  # 0037
    "staff.schedule_mode",                     # 0038
    "tenants.default_business_id",             # 0042
    "outreach_messages.provider_call_started_at", # 0043
    "outreach_messages.delivery_lease_expires_at", # 0044
)

DUPLICATE_INDEXES = (
    "ix_businesses_tenant_id",
    "ix_contact_channel_consents_lookup",
)
REQUIRED_UNIQUE_CONSTRAINTS = (
    "uq_businesses_tenant_id",
    "uq_contact_channel_consent_scope",
)
LEGACY_OUTREACH_STATUSES = {
    "scheduled", "sending", "sent", "delivered", "failed", "dry_run"
}


REQUIRED_TABLES_QUERY = """
SELECT t.name,
       to_regclass(format('%%I.%%I', %s::text, t.name)) IS NOT NULL
FROM unnest(%s::text[]) AS t(name)
"""


def collect_read_only_checks(cursor, schema_name: str) -> dict:
    """Collect migration-specific facts without changing database state."""
    cursor.execute(
        REQUIRED_TABLES_QUERY,
        (schema_name, list(REQUIRED_TABLES)),
    )
    required_table_presence = dict(cursor.fetchall())

    cursor.execute(
        """
        SELECT t.name,
               to_regclass(format('%%I.%%I', %s::text, t.name)) IS NOT NULL
        FROM unnest(%s::text[]) AS t(name)
        """,
        (schema_name, list(FUTURE_TABLES)),
    )
    future_table_presence = dict(cursor.fetchall())

    cursor.execute(
        """
        SELECT table_name || '.' || column_name
        FROM information_schema.columns
        WHERE table_schema = %s
          AND (table_name || '.' || column_name) = ANY(%s)
        """,
        (schema_name, list(FUTURE_COLUMNS)),
    )
    present_future_columns = sorted(row[0] for row in cursor.fetchall())

    cursor.execute(
        """
        SELECT is_nullable
        FROM information_schema.columns
        WHERE table_schema = %s
          AND table_name = 'event_logs'
          AND column_name = 'conversation_id'
        """,
        (schema_name,),
    )
    event_log_conversation_nullable_row = cursor.fetchone()
    event_log_conversation_nullable = (
        event_log_conversation_nullable_row[0]
        if event_log_conversation_nullable_row
        else None
    )

    cursor.execute(
        """
        SELECT COUNT(*)
        FROM tenants
        WHERE default_region_id IS NULL
        """
    )
    tenants_missing_default_region = int(cursor.fetchone()[0])

    cursor.execute(
        """
        SELECT COUNT(*)
        FROM tenants
        WHERE id IS NULL
           OR length(id) > 160
           OR default_region_id IS NULL
           OR length(default_region_id) > 64
           OR btrim(default_region_id) = ''
        """
    )
    tenant_assignment_source_conflicts = int(cursor.fetchone()[0])

    cursor.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE business_count = 0),
            COUNT(*) FILTER (WHERE business_count = 1),
            COUNT(*) FILTER (WHERE business_count > 1)
        FROM (
            SELECT tenant.id, COUNT(business.id) AS business_count
            FROM tenants AS tenant
            LEFT JOIN businesses AS business ON business.tenant_id = tenant.id
            GROUP BY tenant.id
        ) AS tenant_business_counts
        """
    )
    tenants_without_business, tenants_with_one_business, tenants_with_multiple_businesses = (
        int(value) for value in cursor.fetchone()
    )

    # At revision 0029, the buffer columns do not exist. Migration 0037 adds
    # them with DEFAULT 0, so this accurately models its initial conflict test.
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM appointment_slots AS a
        JOIN appointment_slots AS b
          ON a.tenant_id = b.tenant_id
         AND a.business_id = b.business_id
         AND a.staff_id = b.staff_id
         AND a.id < b.id
        WHERE a.status IN ('reserved', 'booked')
          AND b.status IN ('reserved', 'booked')
          AND tsrange(
                a.starts_at AT TIME ZONE 'UTC',
                a.ends_at AT TIME ZONE 'UTC',
                '[)'
              )
              &&
              tsrange(
                b.starts_at AT TIME ZONE 'UTC',
                b.ends_at AT TIME ZONE 'UTC',
                '[)'
              )
        """
    )
    overlapping_active_slots = int(cursor.fetchone()[0])

    cursor.execute(
        """
        SELECT COUNT(*)
        FROM appointment_slots
        WHERE status IS NULL
           OR status NOT IN ('available', 'reserved', 'booked')
        """
    )
    unsupported_slot_statuses = int(cursor.fetchone()[0])

    cursor.execute(
        """
        SELECT COUNT(*)
        FROM appointment_slots
        WHERE status IN ('reserved', 'booked')
          AND (starts_at IS NULL OR ends_at IS NULL OR starts_at >= ends_at)
        """
    )
    invalid_active_slot_ranges = int(cursor.fetchone()[0])

    cursor.execute(
        """
        SELECT COUNT(*)
        FROM event_logs
        WHERE conversation_id IS NULL
          AND source = 'conversation_sms_composer'
        """
    )
    nullable_composer_event_rows = int(cursor.fetchone()[0])

    cursor.execute(
        """
        SELECT status, COUNT(*)
        FROM outreach_messages
        GROUP BY status
        ORDER BY status
        """
    )
    outreach_status_counts = {status: int(count) for status, count in cursor.fetchall()}

    cursor.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'
        ),
        has_database_privilege(current_user, current_database(), 'CREATE')
        """
    )
    btree_gist_installed, database_create_privilege = cursor.fetchone()

    cursor.execute(
        """
        SELECT idx.relname, i.indisvalid, i.indisready
        FROM pg_index AS i
        JOIN pg_class AS idx ON idx.oid = i.indexrelid
        JOIN pg_namespace AS ns ON ns.oid = idx.relnamespace
        WHERE ns.nspname = %s
          AND idx.relname = ANY(%s)
        """,
        (schema_name, list(DUPLICATE_INDEXES)),
    )
    duplicate_index_states = {
        name: {"valid": bool(valid), "ready": bool(ready)}
        for name, valid, ready in cursor.fetchall()
    }

    cursor.execute(
        """
        SELECT c.conname, c.contype, c.convalidated,
               COALESCE(i.indisvalid, false), COALESCE(i.indisready, false)
        FROM pg_constraint AS c
        JOIN pg_namespace AS ns ON ns.oid = c.connamespace
        LEFT JOIN pg_index AS i ON i.indexrelid = c.conindid
        WHERE ns.nspname = %s
          AND c.conname = ANY(%s)
        """,
        (schema_name, list(REQUIRED_UNIQUE_CONSTRAINTS)),
    )
    unique_constraint_states = {
        name: {
            "type": constraint_type,
            "validated": bool(validated),
            "index_valid": bool(index_valid),
            "index_ready": bool(index_ready),
        }
        for name, constraint_type, validated, index_valid, index_ready
        in cursor.fetchall()
    }

    return {
        "required_table_presence": required_table_presence,
        "future_table_presence": future_table_presence,
        "present_future_columns": present_future_columns,
        "event_log_conversation_nullable": event_log_conversation_nullable,
        "tenants_missing_default_region": tenants_missing_default_region,
        "tenant_assignment_source_conflicts": tenant_assignment_source_conflicts,
        "tenants_without_business": tenants_without_business,
        "tenants_with_one_business": tenants_with_one_business,
        "tenants_with_multiple_businesses": tenants_with_multiple_businesses,
        "overlapping_active_slots": overlapping_active_slots,
        "unsupported_slot_statuses": unsupported_slot_statuses,
        "invalid_active_slot_ranges": invalid_active_slot_ranges,
        "nullable_composer_event_rows": nullable_composer_event_rows,
        "outreach_status_counts": outreach_status_counts,
        "btree_gist_installed": bool(btree_gist_installed),
        "database_create_privilege": bool(database_create_privilege),
        "duplicate_index_states": duplicate_index_states,
        "unique_constraint_states": unique_constraint_states,
    }


def evaluate_preflight(identity: tuple, revisions: list[str], report: dict) -> list[str]:
    """Return every blocking condition; informational counts remain in the report."""
    failures: list[str] = []
    database_name, database_role, schema_name = identity

    if database_name != EXPECTED_DATABASE:
        failures.append(f"unexpected database {database_name!r}")
    if database_role != EXPECTED_ROLE:
        failures.append(f"unexpected database role {database_role!r}")
    if schema_name != EXPECTED_SCHEMA:
        failures.append(f"unexpected schema {schema_name!r}")
    if revisions != [EXPECTED_REVISION]:
        failures.append(
            f"revision must be exactly {EXPECTED_REVISION}; observed {revisions!r}"
        )

    missing_tables = sorted(
        name for name, present in report["required_table_presence"].items()
        if not present
    )
    if missing_tables:
        failures.append("required tables missing: " + ", ".join(missing_tables))

    unexpected_future_tables = sorted(
        name for name, present in report["future_table_presence"].items()
        if present
    )
    if unexpected_future_tables:
        failures.append(
            "future migration tables already exist at revision 0029: "
            + ", ".join(unexpected_future_tables)
        )
    if report["present_future_columns"]:
        failures.append(
            "future migration columns already exist at revision 0029: "
            + ", ".join(report["present_future_columns"])
        )
    if report["event_log_conversation_nullable"] != "NO":
        failures.append(
            "event_logs.conversation_id must still be NOT NULL at revision 0029"
        )

    if report["tenants_missing_default_region"]:
        failures.append("tenants with NULL default_region_id block migration 0030")
    if report["tenant_assignment_source_conflicts"]:
        failures.append(
            "tenant IDs or region values cannot fit migration 0030 target columns"
        )
    if report["overlapping_active_slots"]:
        failures.append("overlapping reserved/booked slots block migration 0037")
    if report["unsupported_slot_statuses"]:
        failures.append("unsupported appointment slot statuses block migration 0037")
    if report["invalid_active_slot_ranges"]:
        failures.append("reserved/booked appointment slots with invalid time ranges block migration 0037")

    outreach_statuses = set(report["outreach_status_counts"])
    unexpected_statuses = sorted(outreach_statuses - LEGACY_OUTREACH_STATUSES)
    if unexpected_statuses:
        failures.append(
            "outreach statuses are inconsistent with the pre-0043 schema: "
            + ", ".join(unexpected_statuses)
        )
    sending_rows = report["outreach_status_counts"].get("sending", 0)
    if sending_rows:
        failures.append(
            f"{sending_rows} outreach rows remain in sending state; resolve or "
            "review them before the migration window"
        )

    if not report["btree_gist_installed"] and not report["database_create_privilege"]:
        failures.append(
            "btree_gist is absent and the database role lacks CREATE privilege"
        )

    for name in DUPLICATE_INDEXES:
        state = report["duplicate_index_states"].get(name)
        if not state or not state["valid"] or not state["ready"]:
            failures.append(
                f"expected valid pre-0046 duplicate index is missing or invalid: {name}"
            )

    for name in REQUIRED_UNIQUE_CONSTRAINTS:
        state = report["unique_constraint_states"].get(name)
        if (
            not state
            or state["type"] != "u"
            or not state["validated"]
            or not state["index_valid"]
            or not state["index_ready"]
        ):
            failures.append(
                f"required unique constraint/backing index is missing or invalid: {name}"
            )

    return failures


def main() -> int:
    try:
        migration_chain = verify_migration_chain(REPOSITORY_ROOT / "migrations" / "versions")
        with psycopg.connect(settings.database_url, connect_timeout=10) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute(
                    "SELECT current_database(), current_user, current_schema()"
                )
                identity = cursor.fetchone()

                cursor.execute(
                    "SELECT version_num FROM alembic_version ORDER BY version_num"
                )
                revisions = [row[0] for row in cursor.fetchall()]

                report = collect_read_only_checks(cursor, identity[2])
                output = {
                    "database": identity[0],
                    "role": identity[1],
                    "schema": identity[2],
                    "alembic_revisions": revisions,
                    "expected_start_revision": EXPECTED_REVISION,
                    "verified_migration_chain": migration_chain,
                    **report,
                    "read_only": True,
                }
                print(json.dumps(output, indent=2, sort_keys=True))

                failures = evaluate_preflight(identity, revisions, report)
                if failures:
                    raise RuntimeError("; ".join(failures))

                print(
                    "READ_ONLY_PREFLIGHT=PASS "
                    "(0029 -> 0046 pre-migration checks passed; no database writes)"
                )
                return 0

    except Exception as exc:
        print(
            f"READ_ONLY_PREFLIGHT=FAIL: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
