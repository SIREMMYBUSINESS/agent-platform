"""Single-use, explicitly authorized production Alembic migration executor.

This command is only intended to run inside the ephemeral, private Railway
Sandbox created by the protected GitHub Actions workflow. It never pauses or
resumes the application service and it never performs automatic rollback/retry.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

START_REVISION = "0029_single_worker_heartbeat"
TARGET_REVISION = "0046_redundant_index_cleanup"
EXPECTED_DATABASE = "railway"
EXPECTED_ROLE = "postgres"
EXPECTED_SCHEMA = "public"
LOCK_KEY = (17012026, 46)


def require_gate(name: str) -> None:
    if os.environ.get(name) != "true":
        raise RuntimeError(f"required authorization gate {name} is not true")


def main() -> int:
    stage = "initialization"
    lock_connection = None
    lock_acquired = False

    try:
        require_gate("PRODUCTION_MIGRATION_AUTHORIZED")
        require_gate("OUTREACH_QUIESCENCE_VERIFIED")
        require_gate("PRODUCTION_BACKUP_RESTORE_VERIFIED")

        if os.environ.get("ENVIRONMENT") != "production":
            raise RuntimeError("environment is not production")
        if os.environ.get("DEPLOYMENT_REGION_ID") != "eu-west-1":
            raise RuntimeError("deployment region guard mismatch")
        if os.environ.get("DATABASE_REGION_ID") != "eu-west-1":
            raise RuntimeError("database region guard mismatch")
        if os.environ.get("TENANT_REGION_ROUTING_ENABLED", "").lower() != "false":
            raise RuntimeError("tenant region routing must remain disabled")

        release_commit = os.environ.get("PRODUCTION_RELEASE_COMMIT", "")
        if not re.fullmatch(r"[0-9a-f]{40}", release_commit):
            raise RuntimeError("release commit must be a full lowercase SHA")

        from app.runtime_entry import (
            materialize_database_ssl_root_cert,
            materialize_database_url,
            require_verified_database_tls,
        )

        require_verified_database_tls()
        materialize_database_url()
        materialize_database_ssl_root_cert()

        import psycopg
        from alembic import command
        from alembic.config import Config
        from app.config import settings
        from scripts.production_migration_preflight import main as run_preflight

        stage = "advisory-lock"
        lock_connection = psycopg.connect(
            settings.database_url, connect_timeout=10, autocommit=True
        )
        with lock_connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", LOCK_KEY)
            lock_acquired = bool(cursor.fetchone()[0])
        if not lock_acquired:
            raise RuntimeError("another guarded production migration holds the advisory lock")

        stage = "pre-migration-identity"
        with lock_connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_database(), current_user, current_schema()"
            )
            identity = cursor.fetchone()
            cursor.execute(
                "SELECT version_num FROM alembic_version ORDER BY version_num"
            )
            revisions = [row[0] for row in cursor.fetchall()]

        if identity != (EXPECTED_DATABASE, EXPECTED_ROLE, EXPECTED_SCHEMA):
            raise RuntimeError("production database identity does not match the reviewed target")
        if revisions != [START_REVISION]:
            raise RuntimeError("database is not at the exact reviewed starting revision")

        stage = "immediate-read-only-preflight"
        if run_preflight() != 0:
            raise RuntimeError("immediate read-only preflight did not pass")

        stage = "alembic-upgrade"
        config = Config(str(ROOT / "alembic.ini"))
        command.upgrade(config, TARGET_REVISION)

        stage = "post-migration-verification"
        with lock_connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_database(), current_user, current_schema()"
            )
            after_identity = cursor.fetchone()
            cursor.execute(
                "SELECT version_num FROM alembic_version ORDER BY version_num"
            )
            after_revisions = [row[0] for row in cursor.fetchall()]
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'btree_gist')"
            )
            btree_gist_installed = bool(cursor.fetchone()[0])
            cursor.execute(
                "SELECT COUNT(*) FROM tenants WHERE default_region_id IS NULL"
            )
            tenants_missing_default_region = int(cursor.fetchone()[0])

            required_tables = [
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
            ]
            cursor.execute(
                """
                SELECT t.name,
                       to_regclass(format('%%I.%%I', %s::text, t.name)) IS NOT NULL
                FROM unnest(%s::text[]) AS t(name)
                """,
                (EXPECTED_SCHEMA, required_tables),
            )
            table_presence = dict(cursor.fetchall())
            missing_tables = sorted(
                name for name, present in table_presence.items() if not present
            )

            cursor.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE column_name = 'provider_call_started_at'),
                    COUNT(*) FILTER (WHERE column_name = 'delivery_lease_expires_at')
                FROM information_schema.columns
                WHERE table_schema = %s
                  AND table_name = 'outreach_messages'
                """,
                (EXPECTED_SCHEMA,),
            )
            outreach_columns = cursor.fetchone()

            cursor.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_index AS i
                    JOIN pg_class AS idx ON idx.oid = i.indexrelid
                    JOIN pg_namespace AS ns ON ns.oid = idx.relnamespace
                    WHERE ns.nspname = %s
                      AND idx.relname = 'ix_outreach_messages_delivery_lease'
                      AND i.indisvalid AND i.indisready
                )
                """,
                (EXPECTED_SCHEMA,),
            )
            outreach_lease_index_valid = bool(cursor.fetchone()[0])

            cursor.execute(
                "SELECT COUNT(*) FROM outreach_messages WHERE status = 'sending'"
            )
            sending_outreach_rows = int(cursor.fetchone()[0])

            cursor.execute(
                """
                SELECT idx.relname
                FROM pg_class AS idx
                JOIN pg_namespace AS ns ON ns.oid = idx.relnamespace
                WHERE ns.nspname = %s
                  AND idx.relname = ANY(%s)
                """,
                (
                    EXPECTED_SCHEMA,
                    ["ix_businesses_tenant_id", "ix_contact_channel_consents_lookup"],
                ),
            )
            remaining_duplicate_indexes = sorted(row[0] for row in cursor.fetchall())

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
                (
                    EXPECTED_SCHEMA,
                    ["uq_businesses_tenant_id", "uq_contact_channel_consent_scope"],
                ),
            )
            unique_constraints = {
                name: (kind, bool(validated), bool(index_valid), bool(index_ready))
                for name, kind, validated, index_valid, index_ready
                in cursor.fetchall()
            }

        if after_identity != (EXPECTED_DATABASE, EXPECTED_ROLE, EXPECTED_SCHEMA):
            raise RuntimeError("database identity changed during migration")
        if after_revisions != [TARGET_REVISION]:
            raise RuntimeError("Alembic did not finish at the exact target revision")
        if not btree_gist_installed:
            raise RuntimeError("btree_gist extension is missing after migration 0037")
        if tenants_missing_default_region:
            raise RuntimeError("tenant default-region verification failed")
        if missing_tables:
            raise RuntimeError("one or more expected post-migration tables are missing")
        if outreach_columns != (1, 1) or not outreach_lease_index_valid:
            raise RuntimeError("outreach provider/lease columns or lease index are missing")
        if sending_outreach_rows:
            raise RuntimeError("outreach rows remain in sending state after migration")
        if remaining_duplicate_indexes:
            raise RuntimeError(
                "redundant indexes remain after migration 0046: "
                + ", ".join(remaining_duplicate_indexes)
            )
        for name in ("uq_businesses_tenant_id", "uq_contact_channel_consent_scope"):
            state = unique_constraints.get(name)
            if (
                not state
                or state[0] != "u"
                or not state[1]
                or not state[2]
                or not state[3]
            ):
                raise RuntimeError(
                    f"required unique constraint/backing index is missing or invalid: {name}"
                )

        report = {
            "release_commit": release_commit,
            "database": after_identity[0],
            "role": after_identity[1],
            "schema": after_identity[2],
            "starting_revision": START_REVISION,
            "final_revision": after_revisions[0],
            "btree_gist_installed": btree_gist_installed,
            "tenants_missing_default_region": tenants_missing_default_region,
            "required_tables_present": table_presence,
            "outreach_provider_and_lease_columns_present": outreach_columns == (1, 1),
            "outreach_lease_index_valid": outreach_lease_index_valid,
            "sending_outreach_rows": sending_outreach_rows,
            "redundant_indexes_removed": not remaining_duplicate_indexes,
            "unique_constraints_retained_and_valid": unique_constraints,
            "api_worker_paused_by_executor": False,
            "automatic_retry": False,
            "automatic_rollback": False,
        }
        print(json.dumps(report, indent=2, sort_keys=True), flush=True)
        print("PRODUCTION_MIGRATION=PASS", flush=True)
        return 0

    except Exception as exc:
        print(
            f"PRODUCTION_MIGRATION=FAIL stage={stage} error_type={type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    finally:
        if lock_connection is not None:
            if lock_acquired:
                try:
                    with lock_connection.cursor() as cursor:
                        cursor.execute("SELECT pg_advisory_unlock(%s, %s)", LOCK_KEY)
                except Exception:
                    print(
                        "WARNING: advisory unlock failed; closing the PostgreSQL "
                        "session releases its session-level lock.",
                        file=sys.stderr,
                        flush=True,
                    )
            try:
                lock_connection.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
