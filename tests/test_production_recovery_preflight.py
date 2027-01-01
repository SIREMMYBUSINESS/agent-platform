from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest

from scripts.production_recovery_preflight import classify_report, collect_report, report_exit_code


def test_classification_never_treats_ambiguous_outcomes_as_healthy():
    base = {
        "schema_contract": {"ok": True},
        "revision_contract": {"ok": True},
        "worker": {"fresh_and_identified": True},
        "queue": {"status_counts": {}, "stale_running_tasks": 0, "retryable_tasks": 0, "due_waiting_tasks": 0},
        "ambiguous_provider_outcomes": {
            "messages_outcome_unknown": 0,
            "messages_sending_after_provider_call_start": 0,
            "messages_sending_with_expired_lease_and_no_call_start": 0,
            "messages_sending_with_expired_lease_after_call_start": 0,
            "attempts_outcome_unknown": 0,
            "attempts_claimed_with_call_started_but_unfinished": 0,
        },
    }
    assert classify_report(base) == "HEALTHY_NO_AMBIGUOUS_WORK"

    ambiguous = {**base, "ambiguous_provider_outcomes": {
        **base["ambiguous_provider_outcomes"],
        "messages_sending_after_provider_call_start": 1,
    }}
    assert classify_report(ambiguous) == "REVIEW_REQUIRED"

    stale = {**base, "queue": {**base["queue"], "stale_running_tasks": 1}}
    assert classify_report(stale) == "REVIEW_REQUIRED"

    blocked = {**base, "schema_contract": {"ok": False}}
    assert classify_report(blocked) == "BLOCKED_SCHEMA"


@pytest.mark.parametrize(
    ("status", "expected_exit"),
    [
        ("HEALTHY_NO_AMBIGUOUS_WORK", 0),
        ("BLOCKED_SCHEMA", 2),
        ("WORKER_UNHEALTHY", 2),
        ("REVIEW_REQUIRED", 2),
        ("WORK_PENDING", 2),
        ("UNRECOGNIZED_STATUS", 2),
    ],
)
def test_inventory_exit_code_is_success_only_for_fully_healthy_report(status, expected_exit):
    # The caller still prints and preserves the complete report before using this code.
    assert report_exit_code({"overall_status": status, "read_only": True}) == expected_exit


@pytest.mark.postgres
def test_recovery_report_reads_exact_revision_schema_worker_queue_and_attempts():
    dsn = os.environ.get("POSTGRES_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("POSTGRES_TEST_DATABASE_URL is not configured")
    if dsn.startswith("postgresql+psycopg://"):
        dsn = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    schema = f"recovery_preflight_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        options = f"-c search_path={schema},public"
        with psycopg.connect(dsn, options=options) as setup:
            setup.execute("""
                CREATE TABLE alembic_version (version_num varchar(128) NOT NULL);
                INSERT INTO alembic_version VALUES ('0044_outreach_delivery_leases');

                CREATE TABLE outreach_messages (
                    id uuid PRIMARY KEY,
                    status text NOT NULL,
                    attempts integer NOT NULL,
                    provider_call_started_at timestamptz,
                    delivery_lease_expires_at timestamptz,
                    provider_status text,
                    provider_message_id text,
                    updated_at timestamptz NOT NULL,
                    CONSTRAINT ck_outreach_messages_status CHECK (
                        status IN ('scheduled','sending','sent','delivered','failed','outcome_unknown','dry_run')
                    )
                );
                INSERT INTO outreach_messages VALUES
                    ('00000000-0000-0000-0000-000000000001','outcome_unknown',1,NULL,NULL,NULL,NULL,now()),
                    ('00000000-0000-0000-0000-000000000002','sending',1,now()-interval '2 minutes',now()-interval '1 minute',NULL,NULL,now()),
                    ('00000000-0000-0000-0000-000000000003','sending',1,NULL,now()-interval '1 minute',NULL,NULL,now());

                CREATE TABLE outreach_delivery_attempts (
                    id uuid PRIMARY KEY,
                    tenant_id text NOT NULL,
                    business_id text NOT NULL,
                    message_id uuid NOT NULL,
                    attempt_number integer NOT NULL,
                    call_started_at timestamptz,
                    finished_at timestamptz,
                    outcome varchar(24) NOT NULL,
                    provider_message_id varchar(160),
                    http_status integer,
                    error_code varchar(80),
                    retry_after_seconds integer,
                    created_at timestamptz NOT NULL,
                    CONSTRAINT ck_outreach_delivery_attempts_number CHECK (attempt_number >= 1),
                    CONSTRAINT ck_outreach_delivery_attempts_outcome CHECK (
                        outcome IN ('claimed','accepted','definite_failure','retryable','outcome_unknown','not_started')
                    ),
                    CONSTRAINT uq_outreach_delivery_attempts_number UNIQUE (message_id, attempt_number)
                );
                INSERT INTO outreach_delivery_attempts VALUES
                    ('00000000-0000-0000-0000-000000000011','t','b','00000000-0000-0000-0000-000000000001',1,NULL,now(),'outcome_unknown',NULL,NULL,'ambiguous',NULL,now()),
                    ('00000000-0000-0000-0000-000000000012','t','b','00000000-0000-0000-0000-000000000002',1,now()-interval '2 minutes',NULL,'claimed',NULL,NULL,NULL,NULL,now());

                CREATE TABLE queue_task_records (
                    id uuid PRIMARY KEY, domain text NOT NULL, status text NOT NULL,
                    attempts integer NOT NULL, max_attempts integer NOT NULL,
                    available_at timestamptz NOT NULL, started_at timestamptz,
                    created_at timestamptz NOT NULL, completed_at timestamptz
                );
                INSERT INTO queue_task_records VALUES
                    ('00000000-0000-0000-0000-000000000021','outreach','retrying',1,5,now(),NULL,now(),NULL),
                    ('00000000-0000-0000-0000-000000000022','inbound','running',1,5,now(),now()-interval '10 minutes',now(),NULL),
                    ('00000000-0000-0000-0000-000000000023','outreach','pending',0,5,now()-interval '1 minute',NULL,now(),NULL);

                CREATE TABLE worker_heartbeats (
                    worker_id varchar(120) PRIMARY KEY, region_id varchar(64) NOT NULL,
                    status varchar(16) NOT NULL, started_at timestamptz NOT NULL,
                    heartbeat_at timestamptz NOT NULL
                );
                INSERT INTO worker_heartbeats VALUES
                    ('worker-service-id','eu-west-1','running',now()-interval '1 hour',now());
            """, prepare=False)
            setup.commit()

        with psycopg.connect(dsn, options=options, row_factory=psycopg.rows.dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                report = collect_report(
                    cursor,
                    expected_worker_id="worker-service-id",
                    expected_region_id="eu-west-1",
                    heartbeat_max_age_seconds=45,
                    queue_stale_seconds=120,
                )
                assert report["read_only"] is True
                assert report["alembic"]["exact_revision"] == "0044_outreach_delivery_leases"
                assert report["revision_contract"]["ok"] is True
                assert report["schema_contract"]["ok"] is True
                assert report["worker"]["fresh_and_identified"] is True
                assert report["queue"]["retryable_tasks"] == 1
                assert report["queue"]["due_waiting_tasks"] == 1
                assert report["queue"]["stale_running_tasks"] == 1
                assert report["outreach"]["message_status_counts"]["sending"] == 2
                assert report["outreach"]["attempt_outcome_counts"]["claimed"] == 1
                assert report["ambiguous_provider_outcomes"]["messages_sending_after_provider_call_start"] == 1
                assert report["ambiguous_provider_outcomes"]["messages_sending_with_expired_lease_and_no_call_start"] == 1
                assert report["ambiguous_provider_outcomes"]["messages_sending_with_expired_lease_after_call_start"] == 1
                assert report["ambiguous_provider_outcomes"]["attempts_outcome_unknown"] == 1
                assert report["ambiguous_provider_outcomes"]["attempts_claimed_with_call_started_but_unfinished"] == 1
                assert report["overall_status"] == "REVIEW_REQUIRED"
                with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                    cursor.execute("INSERT INTO worker_heartbeats VALUES ('forbidden','eu-west-1','running',now(),now())")
            connection.rollback()
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')

@pytest.mark.postgres
def test_missing_worker_started_at_is_reported_as_blocked_schema():
    dsn = os.environ.get("POSTGRES_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("POSTGRES_TEST_DATABASE_URL is not configured")
    if dsn.startswith("postgresql+psycopg://"):
        dsn = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    schema = f"recovery_missing_worker_column_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        options = f"-c search_path={schema},public"
        with psycopg.connect(dsn, options=options) as setup:
            setup.execute("""
                CREATE TABLE worker_heartbeats (
                    worker_id varchar(120) PRIMARY KEY,
                    region_id varchar(64) NOT NULL,
                    status varchar(16) NOT NULL,
                    heartbeat_at timestamptz NOT NULL
                )
            """)
            setup.commit()

        with psycopg.connect(dsn, options=options, row_factory=psycopg.rows.dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                report = collect_report(
                    cursor,
                    expected_worker_id="worker-service-id",
                    expected_region_id="eu-west-1",
                )
                assert report["schema_contract"]["ok"] is False
                assert report["schema_contract"]["missing_columns"]["worker_heartbeats"] == ["started_at"]
                assert report["overall_status"] == "BLOCKED_SCHEMA"
            connection.rollback()
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
