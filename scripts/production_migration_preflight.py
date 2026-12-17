"""Read-only gate checks before the Agent Platform production Alembic upgrade.

This script intentionally performs no writes and refuses to continue if the
production database is not at the reviewed starting revision.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

# Running this file directly puts scripts/ (not the repository root) first on
# sys.path. Prefer the checked-out source over any installed top-level package.
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

# "app" is a namespace package in this repository, so app.__file__ is None.
# Validate the concrete config module that the preflight will actually import.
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


EXPECTED_DATABASE = "railway"
EXPECTED_ROLE = "postgres"
EXPECTED_REVISION = "0029_single_worker_heartbeat"


def main() -> int:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=10) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")

                cursor.execute(
                    "SELECT current_database(), current_user, current_schema()"
                )
                database_name, database_role, schema_name = cursor.fetchone()

                cursor.execute(
                    "SELECT version_num FROM alembic_version ORDER BY version_num"
                )
                revisions = [row[0] for row in cursor.fetchall()]

                required_tables = (
                    "tenants",
                    "appointment_slots",
                    "outreach_messages",
                )
                cursor.execute(
                    """
                    SELECT t.name,
                           to_regclass(format('%%I.%%I', %s, t.name)) IS NOT NULL
                    FROM unnest(%s::text[]) AS t(name)
                    """,
                    (schema_name, list(required_tables)),
                )
                table_presence = dict(cursor.fetchall())
                missing_tables = [
                    name for name, present in table_presence.items() if not present
                ]
                if missing_tables:
                    raise RuntimeError(
                        "Required preflight tables are missing: "
                        + ", ".join(sorted(missing_tables))
                    )

                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM tenants
                    WHERE default_region_id IS NULL
                    """
                )
                tenants_missing_default_region = cursor.fetchone()[0]

                # Migration 0037 adds both buffer columns with DEFAULT 0.
                # This query models the initial overlap check performed by
                # that migration before its exclusion constraint is created.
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
                overlapping_active_slots = cursor.fetchone()[0]

                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM appointment_slots
                    WHERE status IS NULL
                       OR status NOT IN ('available', 'reserved', 'booked')
                    """
                )
                unsupported_slot_statuses = cursor.fetchone()[0]

                cursor.execute(
                    """
                    SELECT
                        COUNT(*) FILTER (WHERE status = 'sending'),
                        COUNT(*) FILTER (WHERE status = 'scheduled')
                    FROM outreach_messages
                    """
                )
                sending_outreach_rows, scheduled_outreach_rows = cursor.fetchone()

                cursor.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'
                    )
                    """
                )
                btree_gist_installed = cursor.fetchone()[0]

                report = {
                    "database": database_name,
                    "role": database_role,
                    "schema": schema_name,
                    "alembic_revisions": revisions,
                    "expected_start_revision": EXPECTED_REVISION,
                    "tenants_missing_default_region": tenants_missing_default_region,
                    "overlapping_active_slots": overlapping_active_slots,
                    "unsupported_slot_statuses": unsupported_slot_statuses,
                    "sending_outreach_rows": sending_outreach_rows,
                    "scheduled_outreach_rows": scheduled_outreach_rows,
                    "btree_gist_installed": btree_gist_installed,
                    "required_tables_present": table_presence,
                }
                print(json.dumps(report, indent=2, sort_keys=True))

                if database_name != EXPECTED_DATABASE:
                    raise RuntimeError(
                        f"Connected to unexpected database {database_name!r}; "
                        f"expected {EXPECTED_DATABASE!r}."
                    )
                if database_role != EXPECTED_ROLE:
                    raise RuntimeError(
                        f"Connected as unexpected role {database_role!r}; "
                        f"expected {EXPECTED_ROLE!r}."
                    )
                if schema_name != "public":
                    raise RuntimeError("Production schema is not public.")
                if revisions != [EXPECTED_REVISION]:
                    raise RuntimeError(
                        "Production Alembic revision does not match the reviewed "
                        f"starting point {EXPECTED_REVISION}; refusing to proceed."
                    )
                if tenants_missing_default_region:
                    raise RuntimeError(
                        "Tenants without default_region_id must be resolved before "
                        "migration 0030."
                    )
                if overlapping_active_slots:
                    raise RuntimeError(
                        "Overlapping active appointment slots must be resolved "
                        "before migration 0037."
                    )
                if unsupported_slot_statuses:
                    raise RuntimeError(
                        "Unsupported appointment slot statuses must be resolved "
                        "before migration 0037."
                    )

                # btree_gist_installed=False is informational: migration 0037
                # creates the extension itself.
                print(
                    "READ_ONLY_PREFLIGHT=PASS "
                    "(no database writes were performed)"
                )
                return 0

    except Exception as exc:
        # Do not print connection objects, DSNs, or environment values.
        print(
            f"READ_ONLY_PREFLIGHT=FAIL: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
