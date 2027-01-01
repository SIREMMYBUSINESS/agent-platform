from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest

from scripts.production_recovery_preflight import collect_report


@pytest.mark.postgres
def test_missing_outreach_recovery_columns_and_attempt_table_are_blocked():
    """The known pre-0043/0044 production gap must never look inventory-ready."""
    dsn = os.environ.get("POSTGRES_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("POSTGRES_TEST_DATABASE_URL is not configured")
    if dsn.startswith("postgresql+psycopg://"):
        dsn = dsn.replace("postgresql+psycopg://", "postgresql://", 1)

    schema = f"recovery_missing_outreach_contract_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')

    try:
        options = f"-c search_path={schema},public"
        with psycopg.connect(dsn, options=options) as setup:
            setup.execute("""
                CREATE TABLE alembic_version (version_num varchar(128) NOT NULL);
                INSERT INTO alembic_version VALUES ('0042_tenant_default_business');

                -- Deliberately model the old production shape: the lease and
                -- provider-call boundary columns have not been installed.
                CREATE TABLE outreach_messages (
                    id uuid PRIMARY KEY,
                    status text NOT NULL,
                    attempts integer NOT NULL,
                    provider_status text,
                    provider_message_id text,
                    updated_at timestamptz NOT NULL
                );
            """)
            setup.commit()

        with psycopg.connect(
            dsn, options=options, row_factory=psycopg.rows.dict_row
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                report = collect_report(
                    cursor,
                    expected_worker_id="agent-platform-worker",
                    expected_region_id=None,
                )

                assert report["read_only"] is True
                assert report["alembic"]["exact_revision"] == "0042_tenant_default_business"
                assert report["revision_contract"]["ok"] is False
                assert report["schema_contract"]["ok"] is False
                assert report["schema_contract"]["missing_columns"]["outreach_messages"] == [
                    "delivery_lease_expires_at",
                    "provider_call_started_at",
                ]
                assert "outreach_delivery_attempts" in report["schema_contract"]["missing_columns"]
                assert report["overall_status"] == "BLOCKED_SCHEMA"
                assert report["actions_taken"] == []
            connection.rollback()
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
