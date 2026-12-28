"""Read-only aggregate metadata for sizing the appointment-slot rehearsal.

Only counts, PostgreSQL version, and relation/index byte sizes are emitted.
No row identifiers, timestamps, customer fields, or payloads are selected.
"""
from __future__ import annotations

import json
import sys

from app.runtime_entry import (
    materialize_database_ssl_root_cert,
    materialize_database_url,
    require_verified_database_tls,
)

EXPECTED_DATABASE = "railway"
EXPECTED_ROLE = "postgres"
EXPECTED_SCHEMA = "public"
EXPECTED_REVISION = "0029_single_worker_heartbeat"


def collect(cursor):
    cursor.execute("SET TRANSACTION READ ONLY")
    cursor.execute("SET LOCAL statement_timeout = '120s'")
    cursor.execute(
        "SELECT current_database(), current_user, current_schema(), "
        "current_setting('server_version')"
    )
    database, role, schema, pg_version = cursor.fetchone()
    if (database, role, schema) != (
        EXPECTED_DATABASE, EXPECTED_ROLE, EXPECTED_SCHEMA
    ):
        raise RuntimeError("database identity did not match the production diagnostic contract")

    cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
    revisions = [row[0] for row in cursor.fetchall()]
    if revisions != [EXPECTED_REVISION]:
        raise RuntimeError("Alembic revision did not match the expected pre-0037 schema")

    cursor.execute(
        """
        SELECT
            COUNT(*)::bigint,
            COUNT(*) FILTER (WHERE status IN ('reserved', 'booked'))::bigint,
            COUNT(*) FILTER (WHERE status = 'available')::bigint,
            COUNT(*) FILTER (
                WHERE status IS NULL OR status NOT IN ('available', 'reserved', 'booked')
            )::bigint
        FROM public.appointment_slots
        """
    )
    total_rows, occupied_rows, available_rows, unsupported_rows = (
        int(value) for value in cursor.fetchone()
    )

    cursor.execute(
        """
        SELECT
            pg_relation_size('public.appointment_slots'::regclass)::bigint,
            pg_indexes_size('public.appointment_slots'::regclass)::bigint,
            pg_total_relation_size('public.appointment_slots'::regclass)::bigint
        """
    )
    table_bytes, index_bytes, total_bytes = (int(value) for value in cursor.fetchone())

    cursor.execute(
        """
        SELECT index_class.relname, pg_relation_size(index_class.oid)::bigint
        FROM pg_index AS index_info
        JOIN pg_class AS index_class ON index_class.oid = index_info.indexrelid
        JOIN pg_class AS table_class ON table_class.oid = index_info.indrelid
        JOIN pg_namespace AS namespace ON namespace.oid = table_class.relnamespace
        WHERE namespace.nspname = 'public'
          AND table_class.relname = 'appointment_slots'
        ORDER BY index_class.relname
        """
    )
    indexes = [
        {"name": name, "size_bytes": int(size)}
        for name, size in cursor.fetchall()
    ]

    return {
        "database_identity": "verified",
        "alembic_revision": revisions[0],
        "postgresql_server_version": pg_version,
        "appointment_slots": {
            "row_count": total_rows,
            "occupied_reserved_or_booked_count": occupied_rows,
            "available_count": available_rows,
            "unsupported_status_count": unsupported_rows,
            "table_size_bytes": table_bytes,
            "indexes_size_bytes": index_bytes,
            "total_relation_size_bytes": total_bytes,
            "indexes": indexes,
        },
        "read_only": True,
        "row_level_data_exported": False,
    }


def main() -> int:
    try:
        require_verified_database_tls()
        materialize_database_url()
        materialize_database_ssl_root_cert()
        from app.config import settings
        import psycopg

        with psycopg.connect(settings.database_url, connect_timeout=10) as connection:
            with connection.cursor() as cursor:
                report = collect(cursor)
        print(json.dumps(report, indent=2, sort_keys=True))
        print("PRODUCTION_APPOINTMENT_SLOT_METADATA=PASS")
        return 0
    except Exception as exc:
        print(
            f"PRODUCTION_APPOINTMENT_SLOT_METADATA=FAIL ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
