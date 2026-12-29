"""Isolated PostgreSQL rehearsal for the complete 0029 -> 0046 migration chain.

This script only accepts a local disposable PostgreSQL endpoint. It creates a
fresh schema through Alembic 0029, seeds deterministic synthetic rows, advances
one revision at a time, and reports aggregate timing/WAL/lock/size measurements.
It never reads production or staging credentials.
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
from urllib.parse import urlparse

import psycopg
from alembic import command
from alembic.config import Config
from sqlmodel import Session, select

from app.persistence.models import Business, OutreachMessage, Tenant


START = "0029_single_worker_heartbeat"
TARGETS = [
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
MEASURED_TABLES = (
    "tenants", "businesses", "tenant_database_assignments",
    "appointment_slots", "outreach_messages", "outreach_delivery_attempts",
    "contact_channel_consents",
)


def _dsn() -> str:
    raw = os.environ.get("POSTGRES_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not raw:
        raise RuntimeError("POSTGRES_TEST_DATABASE_URL is required")
    parsed = urlparse(raw.replace("postgresql+psycopg://", "postgresql://", 1))
    if parsed.scheme not in {"postgres", "postgresql"} or parsed.hostname not in {
        "localhost", "127.0.0.1", "postgres"
    }:
        raise RuntimeError("Refusing non-local database endpoint; only local disposable PostgreSQL is permitted")
    return raw.replace("postgresql+psycopg://", "postgresql://", 1)


def _connect(dsn: str):
    return psycopg.connect(dsn, connect_timeout=5)


def _wal_bytes(conn) -> int:
    return int(conn.execute("SELECT wal_bytes FROM pg_stat_wal").fetchone()[0])


def _sizes(conn) -> dict[str, int]:
    rows = conn.execute("""
        SELECT c.relname, pg_total_relation_size(c.oid)
        FROM pg_class AS c
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = current_schema()
          AND c.relkind IN ('r', 'p')
    """).fetchall()
    return {name: int(size) for name, size in rows if name in MEASURED_TABLES}


def _seed_base(dsn: str, outreach_rows: int) -> None:
    with _connect(dsn) as conn:
        conn.execute("""
            INSERT INTO tenants (id, name, region, default_timezone,
                                 default_region_id, supported_region_ids)
            VALUES
              ('tenant-single', 'Synthetic single-business tenant', 'US', 'UTC',
               'us-east-1', '[]'::jsonb),
              ('tenant-multi', 'Synthetic multi-business tenant', 'US', 'UTC',
               'us-east-1', '[]'::jsonb),
              ('tenant-empty', 'Synthetic no-business tenant', 'US', 'UTC',
               'us-east-1', '[]'::jsonb)
        """)
        conn.execute("""
            INSERT INTO businesses (id, tenant_id, name, vertical, region,
                                    timezone, default_language)
            VALUES
              ('business-single', 'tenant-single', 'Synthetic business', 'services', 'US', 'UTC', 'en'),
              ('business-multi-a', 'tenant-multi', 'Synthetic business A', 'services', 'US', 'UTC', 'en'),
              ('business-multi-b', 'tenant-multi', 'Synthetic business B', 'services', 'US', 'UTC', 'en')
        """)
        conn.execute("""
            INSERT INTO campaigns
                (id, tenant_id, business_id, name, channel, audience_filters, status)
            SELECT md5('campaign-' || g)::uuid, 'tenant-single', 'business-single',
                   'Synthetic campaign ' || g, 'sms', '{}'::jsonb, 'active'
            FROM generate_series(1, %s) AS g
        """, (outreach_rows,))
        conn.execute("""
            INSERT INTO contacts (id, tenant_id, business_id, consent_status)
            SELECT 'synthetic-contact-' || g, 'tenant-single', 'business-single', 'unknown'
            FROM generate_series(1, %s) AS g
        """, (outreach_rows,))
        conn.execute("""
            INSERT INTO outreach_messages
                (id, tenant_id, business_id, campaign_id, contact_id, channel,
                 idempotency_key, content, content_hash, status, attempts, scheduled_at)
            SELECT md5('message-' || g)::uuid, 'tenant-single', 'business-single',
                   md5('campaign-' || g)::uuid, 'synthetic-contact-' || g,
                   'sms', 'synthetic-idempotency-' || g, '{}'::jsonb,
                   md5('content-' || g), 'sending', 1, now()
            FROM generate_series(1, %s) AS g
        """, (outreach_rows,))
        conn.commit()


def _listen_0043_phase_events(
    dsn: str, stop: threading.Event, ready: threading.Event,
    events: list[dict[str, object]], errors: list[str],
) -> None:
    """Receive migration-emitted phase boundary events without sampling races."""
    try:
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as conn:
            conn.execute('LISTEN "0043_rehearsal_phase"')
            ready.set()
            drain_deadline = None
            while True:
                notifications = list(conn.notifies(timeout=0.1, stop_after=100))
                for notification in notifications:
                    payload = json.loads(notification.payload)
                    if not isinstance(payload, dict):
                        raise AssertionError("0043 phase notification was not a JSON object")
                    events.append(payload)
                if len(events) >= 17:
                    break
                if stop.is_set():
                    if drain_deadline is None:
                        drain_deadline = time.monotonic() + 5
                    if time.monotonic() >= drain_deadline:
                        break
    except Exception as exc:
        errors.append(type(exc).__name__ + ": " + str(exc))
        ready.set()


def _wal_lsn_to_int(value: str) -> int:
    """Convert PostgreSQL X/Y LSN text to its byte position."""
    high, low = value.split("/", 1)
    return (int(high, 16) << 32) + int(low, 16)


def _phase_metrics_from_events(
    events: list[dict[str, object]],
    phase_attempts: dict[str, str],
) -> dict[str, dict[str, object]]:
    """Require complete boundaries from the attempt that performed each phase."""
    required = {
        "metadata", "constraint_validate", "backfill_insert",
        "backfill_update", "index_messages", "index_attempts",
    }
    if set(phase_attempts) != required:
        raise AssertionError("0043 phase-attempt selection is incomplete")

    grouped: dict[tuple[str, str], dict[str, dict[str, object]]] = {}
    for event in events:
        phase = str(event.get("phase", ""))
        kind = str(event.get("event", ""))
        attempt = str(event.get("attempt", ""))
        if phase not in required or kind not in {"start", "end"}:
            raise AssertionError(f"invalid 0043 phase event: {event!r}")
        if attempt not in {"restart_probe", "measured_retry"}:
            raise AssertionError(f"unexpected 0043 phase attempt: {attempt!r}")
        boundaries = grouped.setdefault((attempt, phase), {})
        if kind in boundaries:
            raise AssertionError(f"duplicate 0043 {attempt} {phase} {kind} boundary")
        boundaries[kind] = event

    # The injected failure intentionally rolls back the first attempt's
    # backfill transaction. Metadata and validation completed; only the
    # autocommit backfill-start marker survives that rollback.
    restart_expected = {
        ("restart_probe", "metadata"): {"start", "end"},
        ("restart_probe", "constraint_validate"): {"start", "end"},
        ("restart_probe", "backfill_insert"): {"start"},
    }
    for key, expected in restart_expected.items():
        observed = set(grouped.get(key, {}))
        if observed != expected:
            raise AssertionError(
                f"0043 restart-probe phase events incomplete for {key}: "
                f"expected={sorted(expected)} observed={sorted(observed)}"
            )
    unexpected_restart = {
        key: sorted(value)
        for key, value in grouped.items()
        if key[0] == "restart_probe" and key not in restart_expected
    }
    if unexpected_restart:
        raise AssertionError(
            f"unexpected 0043 restart-probe phase events: {unexpected_restart}"
        )

    # The successful retry must execute and report all six phases. We use its
    # backfill/index timings, but use the first attempt for metadata and
    # constraint validation because those operations are already committed
    # and are no-ops on retry.
    for phase in required:
        key = ("measured_retry", phase)
        observed = set(grouped.get(key, {}))
        if observed != {"start", "end"}:
            raise AssertionError(
                f"0043 measured-retry {phase} measurement incomplete: "
                f"observed={sorted(observed)}"
            )

    metrics: dict[str, dict[str, object]] = {}
    for phase in sorted(required):
        attempt = phase_attempts[phase]
        boundaries = grouped[(attempt, phase)]
        start, end = boundaries["start"], boundaries["end"]
        start_time, end_time = float(start["timestamp"]), float(end["timestamp"])
        start_lsn, end_lsn = str(start["wal_lsn"]), str(end["wal_lsn"])
        start_lsn_bytes, end_lsn_bytes = (
            _wal_lsn_to_int(start_lsn), _wal_lsn_to_int(end_lsn)
        )
        start_wal, end_wal = int(start["wal_bytes"]), int(end["wal_bytes"])
        if end_time < start_time or end_lsn_bytes < start_lsn_bytes:
            raise AssertionError(f"0043 {phase} phase snapshots are inconsistent")
        if start.get("backend_pid") != end.get("backend_pid"):
            raise AssertionError(f"0043 {phase} boundaries came from different backends")
        metrics[phase] = {
            "duration_seconds": round(end_time - start_time, 6),
            "global_wal_lsn_delta_bytes": end_lsn_bytes - start_lsn_bytes,
            "wal_lsn_start": start_lsn,
            "wal_lsn_end": end_lsn,
            "global_pg_stat_wal_start_bytes": start_wal,
            "global_pg_stat_wal_end_bytes": end_wal,
            "backend_pid": int(start["backend_pid"]),
            "start_application_name": start.get("application_name"),
            "end_application_name": end.get("application_name"),
            "source_attempt": attempt,
            "boundary_measurement": "database-side start/end notifications",
        }
    return metrics


def _builder_identity_matches(observed: tuple, current: tuple) -> bool:
    """Reject stale PIDs unless the same application session is still active."""
    return bool(
        observed
        and current
        and observed[0] == current[0]  # pid
        and observed[1] == current[1]  # backend_start
        and current[2] == "rehearsal:interrupted_index"
        and current[3] == "active"
        and current[4] == "outreach_messages"
    )


def _seed_invalid_outreach_status_index(dsn: str) -> None:
    """Interrupt a live concurrent index build and leave an invalid index for 0043 retry."""
    blocker = psycopg.connect(dsn, connect_timeout=5, autocommit=True)
    builder_errors: list[str] = []
    builder = None
    try:
        # READ COMMITTED releases the statement snapshot after SELECT. Keep a
        # repeatable-read snapshot open so CREATE INDEX CONCURRENTLY must wait
        # for this transaction and cannot disappear before we terminate it.
        blocker.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        blocker.execute("SELECT count(*) FROM outreach_messages").fetchone()

        def build_index():
            try:
                with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as conn:
                    conn.execute("SET application_name = 'rehearsal:interrupted_index'")
                    conn.execute("""
                        CREATE INDEX CONCURRENTLY ix_outreach_messages_status
                        ON outreach_messages (status)
                    """)
            except Exception as exc:
                builder_errors.append(type(exc).__name__)

        builder = threading.Thread(target=build_index, daemon=True)
        builder.start()
        deadline = time.monotonic() + 30
        observed_identity = None
        last_diagnostic = "builder not observed"
        while time.monotonic() < deadline:
            with _connect(dsn) as conn:
                row = conn.execute("""
                    SELECT a.pid, a.backend_start, a.application_name, a.state,
                           p.relid::regclass::text
                    FROM pg_stat_activity AS a
                    JOIN pg_stat_progress_create_index AS p ON p.pid = a.pid
                    WHERE a.datname = current_database()
                      AND a.application_name = 'rehearsal:interrupted_index'
                      AND p.relid = 'outreach_messages'::regclass
                """).fetchone()
            if row:
                observed_identity = (int(row[0]), row[1])
                last_diagnostic = f"observed pid={row[0]} backend_start={row[1]} state={row[3]}"
                break
            if not builder.is_alive():
                break
            time.sleep(0.01)
        if observed_identity is None:
            raise AssertionError(
                "could not observe live rehearsal:interrupted_index backend in "
                f"pg_stat_activity joined to pg_stat_progress_create_index; {last_diagnostic}; "
                f"builder_alive={builder.is_alive()}; builder_errors={builder_errors}"
            )

        # Re-read and verify session identity immediately before termination.
        # If the session exited in between, retry observation rather than
        # terminating a recycled PID.
        terminated = False
        race_diagnostics: list[str] = []
        for attempt in range(5):
            with _connect(dsn) as conn:
                current = conn.execute("""
                    SELECT a.pid, a.backend_start, a.application_name, a.state,
                           p.relid::regclass::text
                    FROM pg_stat_activity AS a
                    JOIN pg_stat_progress_create_index AS p ON p.pid = a.pid
                    WHERE a.datname = current_database()
                      AND a.application_name = 'rehearsal:interrupted_index'
                      AND p.relid = 'outreach_messages'::regclass
                """).fetchone()
                if current and _builder_identity_matches(
                    observed_identity, tuple(current)
                ):
                    terminated = bool(conn.execute(
                        "SELECT pg_terminate_backend(%s)", (int(current[0]),)
                    ).fetchone()[0])
                    if terminated:
                        break
                    race_diagnostics.append(
                        f"attempt {attempt + 1}: verified session vanished before termination"
                    )
                else:
                    race_diagnostics.append(
                        f"attempt {attempt + 1}: builder exited or identity changed; current={current!r}"
                    )
            time.sleep(0.02)
            with _connect(dsn) as conn:
                refreshed = conn.execute("""
                    SELECT a.pid, a.backend_start
                    FROM pg_stat_activity AS a
                    JOIN pg_stat_progress_create_index AS p ON p.pid = a.pid
                    WHERE a.datname = current_database()
                      AND a.application_name = 'rehearsal:interrupted_index'
                      AND p.relid = 'outreach_messages'::regclass
                """).fetchone()
            if refreshed:
                observed_identity = (int(refreshed[0]), refreshed[1])
        if not terminated:
            raise AssertionError(
                "unable to terminate verified concurrent index builder after retries: "
                + "; ".join(race_diagnostics)
            )
        builder.join(timeout=10)
        if builder.is_alive() or not builder_errors:
            raise AssertionError(
                "synthetic concurrent index builder was not interrupted; "
                f"builder_alive={builder.is_alive()}; builder_errors={builder_errors}"
            )
    finally:
        blocker.rollback()
        blocker.close()

    with _connect(dsn) as conn:
        invalid = conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM pg_index
                WHERE indexrelid = to_regclass('public.ix_outreach_messages_status')
                  AND NOT indisvalid
            )
        """).fetchone()[0]
    if not invalid:
        raise AssertionError(
            "interrupted concurrent index did not leave the expected invalid index; "
            f"builder_errors={builder_errors}"
        )


def _seed_pre_0043_producer_rows(dsn: str, count: int = 25) -> None:
    """Seed synthetic producer transactions committed before 0043's snapshot."""
    with _connect(dsn) as conn:
        conn.execute("""
            INSERT INTO contacts (id, tenant_id, business_id, consent_status)
            SELECT 'pre-producer-contact-' || g, 'tenant-single', 'business-single', 'unknown'
            FROM generate_series(1, %s) AS g
        """, (count,))
        conn.execute("""
            INSERT INTO outreach_messages
                (id, tenant_id, business_id, campaign_id, contact_id, channel,
                 idempotency_key, content, content_hash, status, attempts, scheduled_at)
            SELECT md5('pre-producer-message-' || g)::uuid, 'tenant-single',
                   'business-single', md5('campaign-1')::uuid,
                   'pre-producer-contact-' || g, 'sms',
                   'pre-producer-idempotency-' || g, '{}'::jsonb,
                   md5('pre-producer-content-' || g), 'sending', 1, now()
            FROM generate_series(1, %s) AS g
        """, (count,))
        conn.commit()


def _seed_post_0043_sending_rows(dsn: str, count: int = 25) -> None:
    """Model rows accepted by the still-running application between 0043 and 0044."""
    with _connect(dsn) as conn:
        offset = 900_000
        conn.execute("""
            INSERT INTO campaigns
                (id, tenant_id, business_id, name, channel, audience_filters, status)
            SELECT md5('late-campaign-' || g)::uuid, 'tenant-single', 'business-single',
                   'Late synthetic campaign ' || g, 'sms', '{}'::jsonb, 'active'
            FROM generate_series(%s, %s) AS g
        """, (offset + 1, offset + count))
        conn.execute("""
            INSERT INTO contacts (id, tenant_id, business_id, consent_status)
            SELECT 'late-synthetic-contact-' || g, 'tenant-single', 'business-single', 'unknown'
            FROM generate_series(%s, %s) AS g
        """, (offset + 1, offset + count))
        conn.execute("""
            INSERT INTO outreach_messages
                (id, tenant_id, business_id, campaign_id, contact_id, channel,
                 idempotency_key, content, content_hash, status, attempts, scheduled_at)
            SELECT md5('late-message-' || g)::uuid, 'tenant-single', 'business-single',
                   md5('late-campaign-' || g)::uuid, 'late-synthetic-contact-' || g,
                   'sms', 'late-synthetic-idempotency-' || g, '{}'::jsonb,
                   md5('late-content-' || g), 'sending', 1, now()
            FROM generate_series(%s, %s) AS g
        """, (offset + 1, offset + count))
        conn.commit()


def _read_probe(dsn: str, stop: threading.Event, stats: dict[str, int]) -> None:
    """Continuously verify representative table reads without full-table scan load."""
    while not stop.is_set():
        try:
            with _connect(dsn) as conn:
                conn.execute("SELECT 1 FROM tenants LIMIT 1").fetchone()
                conn.execute("SELECT 1 FROM businesses LIMIT 1").fetchone()
                conn.execute("SELECT 1 FROM outreach_messages LIMIT 1").fetchone()
            stats["successful_reads"] += 1
        except Exception:
            stats["read_errors"] += 1
        stop.wait(0.05)


def _producer_writer(
    dsn: str,
    count: int,
    stats: dict[str, object],
) -> None:
    """Start only after 0043's metadata phase has committed and backfill is active."""
    latencies: list[float] = []
    errors = 0
    deadline = time.monotonic() + 120
    detected = False
    while time.monotonic() < deadline:
        try:
            with _connect(dsn) as conn:
                detected = conn.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_stat_activity
                        WHERE datname = current_database()
                          AND application_name = '0043:backfill_snapshot_hold'
                          AND state = 'active'
                          AND query ILIKE '%pg_sleep%'
                          AND pid <> pg_backend_pid()
                    )
                """).fetchone()[0]
            if detected:
                break
        except Exception:
            pass
        time.sleep(0.002)
    if not detected:
        raise AssertionError("producer did not observe the committed-metadata backfill phase")
    stats["producer_started_after_metadata"] = True
    for number in range(1, count + 1):
        began = time.perf_counter()
        try:
            with _connect(dsn) as conn:
                contact_id = f"synthetic-producer-contact-{number}"
                conn.execute(
                    """
                    INSERT INTO contacts (id, tenant_id, business_id, consent_status)
                    VALUES (%s, 'tenant-single', 'business-single', 'unknown')
                    """,
                    (contact_id,),
                )
                conn.execute(
                    """
                    INSERT INTO outreach_messages
                        (id, tenant_id, business_id, campaign_id, contact_id, channel,
                         idempotency_key, content, content_hash, status, attempts, scheduled_at)
                    VALUES
                        (md5('producer-message-' || %s)::uuid, 'tenant-single',
                         'business-single', md5('campaign-1')::uuid, %s, 'sms',
                         'producer-idempotency-' || %s, '{}'::jsonb,
                         md5('producer-content-' || %s), 'sending', 1, now())
                    """,
                    (number, contact_id, number, number),
                )
                conn.commit()
        except Exception:
            errors += 1
        latencies.append(time.perf_counter() - began)
        time.sleep(0.01)
    stats["latencies_seconds"] = latencies
    stats["errors"] = errors
    stats["completed"] = count - errors

def _percentile_ms(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int((len(ordered) - 1) * percentile)))
    return round(ordered[index] * 1000, 3)


def _measure_revision(
    dsn: str, config: Config, revision: str, producer_writes: int = 0
) -> dict[str, object]:
    with _connect(dsn) as conn:
        wal_before = _wal_bytes(conn)
        sizes_before = _sizes(conn)

    stop = threading.Event()
    probe = {"successful_reads": 0, "read_errors": 0}
    monitor = threading.Thread(target=_read_probe, args=(dsn, stop, probe), daemon=True)
    lock_samples = 0
    lock_peak = 0
    monitor_stop = threading.Event()
    phase_stats: dict[str, dict[str, object]] = {}
    lock_monitor_errors: list[str] = []
    phase_events: list[dict[str, object]] = []
    phase_listener_errors: list[str] = []
    phase_listener_stop = threading.Event()
    phase_listener_ready = threading.Event()
    phase_listener = None

    def sample_locks_and_phases():
        nonlocal lock_samples, lock_peak
        while not monitor_stop.wait(0.002):
            try:
                with _connect(dsn) as conn:
                    wal = _wal_bytes(conn)
                    activity = conn.execute("""
                        SELECT a.application_name, a.state, a.pid,
                               (
                                   SELECT count(*)
                                   FROM pg_locks AS l
                                   JOIN pg_class AS c ON c.oid = l.relation
                                   WHERE c.relname = 'outreach_messages'
                                     AND l.mode = 'AccessExclusiveLock'
                                     AND l.granted
                               ) AS outreach_access_exclusive_locks
                        FROM pg_stat_activity AS a
                        WHERE a.datname = current_database()
                          AND a.application_name LIKE '0043:%'
                          AND a.pid <> pg_backend_pid()
                        ORDER BY CASE WHEN a.state = 'active' THEN 0 ELSE 1 END
                        LIMIT 1
                    """).fetchone()
                    waiting = int(conn.execute("""
                        SELECT count(*) FROM pg_stat_activity
                        WHERE datname = current_database()
                          AND wait_event_type = 'Lock'
                    """).fetchone()[0])
                lock_samples += 1
                lock_peak = max(lock_peak, waiting)
                if activity:
                    phase_name = str(activity[0])
                    phase = (
                        "backfill_insert"
                        if phase_name == "0043:backfill_snapshot_hold"
                        else phase_name.split(":", 1)[1]
                    )
                    now = time.perf_counter()
                    entry = phase_stats.setdefault(phase, {
                        "first_sample": now, "last_sample": now,
                        "wal_start_bytes": wal, "wal_end_bytes": wal,
                        "samples": 0, "peak_lock_waiters": 0,
                    })
                    entry["last_sample"] = now
                    entry["wal_end_bytes"] = wal
                    entry["samples"] = int(entry["samples"]) + 1
                    entry["peak_lock_waiters"] = max(
                        int(entry["peak_lock_waiters"]), waiting
                    )
                    entry["outreach_access_exclusive_locks"] = max(
                        int(entry.get("outreach_access_exclusive_locks", 0)),
                        int(activity[3]),
                    )
            except Exception as exc:
                lock_monitor_errors.append(type(exc).__name__ + ": " + str(exc))

    lock_thread = threading.Thread(target=sample_locks_and_phases, daemon=True)
    lock_thread.start()
    restart_recovery_verified = False
    restart_phase_stats: dict[str, dict[str, object]] = {}
    if revision == "0043_outreach_provider_outcomes":
        os.environ["AGENT_PLATFORM_0043_REHEARSAL_TELEMETRY"] = "1"
        os.environ["AGENT_PLATFORM_0043_REHEARSAL_ATTEMPT"] = "restart_probe"
        os.environ.pop("AGENT_PLATFORM_0043_REHEARSAL_PRODUCER_BARRIER", None)
        phase_listener = threading.Thread(
            target=_listen_0043_phase_events,
            args=(dsn, phase_listener_stop, phase_listener_ready,
                  phase_events, phase_listener_errors),
            daemon=True,
        )
        phase_listener.start()
        if not phase_listener_ready.wait(timeout=5):
            raise AssertionError("0043 phase-event listener did not become ready")
        if phase_listener_errors:
            raise AssertionError("0043 phase-event listener failed: " + "; ".join(phase_listener_errors))
        # Force a failure inside the explicit backfill transaction, after the
        # metadata autocommit. The INSERT must roll back with the UPDATE, while
        # committed metadata remains safe for a retry from Alembic 0042.
        with _connect(dsn) as conn:
            conn.execute("""
                CREATE OR REPLACE FUNCTION public.fail_0043_rehearsal_update()
                RETURNS trigger LANGUAGE plpgsql AS $body$
                BEGIN
                    IF NEW.status = 'outcome_unknown'
                       AND NEW.failure_reason = 'legacy_sending_state_ambiguous' THEN
                        RAISE EXCEPTION 'synthetic 0043 restart rehearsal failure';
                    END IF;
                    RETURN NEW;
                END;
                $body$
            """)
            conn.execute("""
                CREATE TRIGGER fail_0043_rehearsal_update
                BEFORE UPDATE ON outreach_messages
                FOR EACH ROW EXECUTE FUNCTION public.fail_0043_rehearsal_update()
            """)
            conn.commit()
        try:
            command.upgrade(config, revision)
        except Exception:
            pass
        else:
            raise AssertionError("0043 restart rehearsal did not inject its expected failure")
        with _connect(dsn) as conn:
            revision_after_failure = conn.execute(
                "SELECT version_num FROM alembic_version"
            ).fetchone()[0]
            metadata_after_failure = conn.execute("""
                SELECT
                  EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'outreach_messages'
                      AND column_name = 'provider_call_started_at'
                  ),
                  to_regclass('public.outreach_delivery_attempts') IS NOT NULL,
                  (SELECT count(*) FROM outreach_delivery_attempts),
                  (SELECT count(*) FROM outreach_messages WHERE status = 'sending')
            """).fetchone()
            conn.execute("DROP TRIGGER fail_0043_rehearsal_update ON outreach_messages")
            conn.execute("DROP FUNCTION public.fail_0043_rehearsal_update()")
            conn.commit()
        if revision_after_failure != "0042_tenant_default_business":
            raise AssertionError(
                f"failed 0043 attempt advanced Alembic revision unexpectedly: {revision_after_failure}"
            )
        if not metadata_after_failure[0] or not metadata_after_failure[1]:
            raise AssertionError("0043 metadata phase was not retained after injected failure")
        if metadata_after_failure[2] != 0 or metadata_after_failure[3] == 0:
            raise AssertionError(
                f"0043 backfill transaction was not rolled back atomically: {metadata_after_failure}"
            )
        restart_recovery_verified = True
        # Keep the real metadata/validation observations from the first
        # attempt. Its backfill transaction is deliberately rolled back, so
        # use backfill/index observations only from the successful retry.
        restart_phase_stats = {
            phase: dict(phase_stats[phase])
            for phase in ("metadata", "constraint_validate")
            if phase in phase_stats
        }
        phase_stats.clear()
        lock_samples = 0
        lock_peak = 0
        os.environ["AGENT_PLATFORM_0043_REHEARSAL_ATTEMPT"] = "measured_retry"
        if producer_writes:
            os.environ["AGENT_PLATFORM_0043_REHEARSAL_PRODUCER_BARRIER"] = "1"
        else:
            os.environ.pop("AGENT_PLATFORM_0043_REHEARSAL_PRODUCER_BARRIER", None)

    monitor.start()
    producer_stats: dict[str, object] = {}
    producer_thread = None
    if revision == "0043_outreach_provider_outcomes" and producer_writes:
        producer_thread = threading.Thread(
            target=_producer_writer,
            args=(dsn, producer_writes, producer_stats),
            daemon=True,
        )
        producer_thread.start()
    started = time.perf_counter()
    try:
        command.upgrade(config, revision)
    finally:
        elapsed = time.perf_counter() - started
        if producer_thread is not None:
            producer_thread.join(timeout=elapsed + 30)
            if producer_thread.is_alive():
                raise AssertionError("concurrent producer did not finish")
        monitor_stop.set()
        stop.set()
        phase_listener_stop.set()
        lock_thread.join(timeout=2)
        monitor.join(timeout=2)
        if phase_listener is not None:
            phase_listener.join(timeout=7)
        if revision == "0043_outreach_provider_outcomes":
            os.environ.pop("AGENT_PLATFORM_0043_REHEARSAL_TELEMETRY", None)
            os.environ.pop("AGENT_PLATFORM_0043_REHEARSAL_ATTEMPT", None)
            os.environ.pop("AGENT_PLATFORM_0043_REHEARSAL_PRODUCER_BARRIER", None)

    if phase_listener is not None and phase_listener.is_alive():
        raise AssertionError("0043 phase-event listener did not shut down")
    if phase_listener_errors:
        raise AssertionError("0043 phase-event listener failed: " + "; ".join(phase_listener_errors))
    if lock_monitor_errors:
        raise AssertionError("0043 lock observer failed: " + "; ".join(lock_monitor_errors))

    with _connect(dsn) as conn:
        wal_after = _wal_bytes(conn)
        sizes_after = _sizes(conn)
        current = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]

    if probe["read_errors"]:
        raise AssertionError("read-only compatibility probe failed during " + revision)
    producer_metrics: dict[str, object] = {}
    if producer_thread is not None:
        latencies = producer_stats.get("latencies_seconds", [])
        if producer_stats.get("errors") != 0 or producer_stats.get("completed") != producer_writes:
            raise AssertionError("concurrent producer writes failed during migration 0043")
        if producer_stats.get("producer_started_after_metadata") is not True:
            raise AssertionError("producer did not start after metadata commit")
        producer_metrics = {
            "producer_started_after_metadata": True,
            "producer_writes_requested": producer_writes,
            "producer_writes_completed": producer_stats["completed"],
            "producer_write_errors": producer_stats["errors"],
            "producer_write_p50_ms": _percentile_ms(latencies, 0.50),
            "producer_write_p95_ms": _percentile_ms(latencies, 0.95),
            "producer_write_max_ms": round(max(latencies, default=0.0) * 1000, 3),
        }

    phase_metrics: dict[str, dict[str, object]] = {}
    if revision == "0043_outreach_provider_outcomes":
        phase_attempts = {
            "metadata": "restart_probe",
            "constraint_validate": "restart_probe",
            "backfill_insert": "measured_retry",
            "backfill_update": "measured_retry",
            "index_messages": "measured_retry",
            "index_attempts": "measured_retry",
        }
        phase_metrics = _phase_metrics_from_events(phase_events, phase_attempts)
        phase_stats_by_attempt = {
            "restart_probe": restart_phase_stats,
            "measured_retry": phase_stats,
        }
        for phase, values in phase_metrics.items():
            observed = phase_stats_by_attempt[values["source_attempt"]].get(phase, {})
            observer_locks = int(observed.get("outreach_access_exclusive_locks", 0))
            if phase in {"constraint_validate", "backfill_insert", "backfill_update"} and observer_locks:
                raise AssertionError(
                    f"0043 independent lock observer saw ACCESS EXCLUSIVE during {phase}"
                )
            values["lock_observer_samples"] = int(observed.get("samples", 0))
            values["lock_observer_access_exclusive_locks"] = observer_locks
            values["lock_observer_peak_waiters"] = int(observed.get("peak_lock_waiters", 0))
            values["access_exclusive_lock_check"] = (
                "PASS: checked by migration backend while phase transaction held its lock"
                if phase in {"constraint_validate", "backfill_insert", "backfill_update"}
                else "not applicable"
            )
            values["wal_attribution_note"] = (
                "Global WAL LSN snapshots at exact database-side boundaries; "
                "includes concurrent producer WAL and is not backend-only attribution. "
                "pg_stat_wal byte counters are retained as supplemental snapshots."
            )


    return {
        "revision": revision,
        "duration_seconds": round(elapsed, 4),
        "wal_bytes_delta": max(0, wal_after - wal_before),
        "phase_measurements": phase_metrics,
        "restart_after_metadata_commit_verified": restart_recovery_verified,
        "relation_size_bytes_delta": {
            name: sizes_after.get(name, 0) - sizes_before.get(name, 0)
            for name in sorted(set(sizes_before) | set(sizes_after))
        },
        "lock_wait_samples": lock_samples,
        "peak_lock_waiters": lock_peak,
        "read_probe_successes": probe["successful_reads"],
        "read_probe_errors": probe["read_errors"],
        "alembic_revision_after": current,
        **producer_metrics,
    }


def _assert_producer_rows(rows: tuple[int, int, int, int, int, int], expected: int) -> None:
    """Require every concurrent insert to be represented in a safe final state."""
    total, classified, still_sending, missing_attempt, unexpected_attempt, missing_lease = rows
    if total != expected:
        raise AssertionError(f"concurrent producer row loss: {rows}")
    if missing_attempt or unexpected_attempt:
        raise AssertionError(f"concurrent producer attempt ledger inconsistency: {rows}")
    if missing_lease:
        raise AssertionError(f"concurrent producer sending row missing 0044 lease: {rows}")
    if classified + still_sending != expected:
        raise AssertionError(f"concurrent producer state classification mismatch: {rows}")


def _assert_data(
    dsn: str, outreach_rows: int, producer_writes: int,
    pre_snapshot_producer_writes: int = 25,
) -> dict[str, object]:
    with _connect(dsn) as conn:
        assignments = conn.execute("""
            SELECT count(*), count(*) FILTER (WHERE home_region_id = 'us-east-1')
            FROM tenant_database_assignments
        """).fetchone()
        defaults = conn.execute("""
            SELECT
              count(*) FILTER (WHERE id = 'tenant-single' AND default_business_id = 'business-single'),
              count(*) FILTER (WHERE id = 'tenant-multi' AND default_business_id IS NULL),
              count(*) FILTER (WHERE id = 'tenant-empty' AND default_business_id IS NULL)
            FROM tenants
        """).fetchone()
        outreach = conn.execute("""
            SELECT
              count(*) FILTER (WHERE status = 'outcome_unknown'),
              count(*) FILTER (WHERE status = 'sending'),
              count(*)
            FROM outreach_messages
            WHERE id IN (
                SELECT md5('message-' || g)::uuid
                FROM generate_series(1, %s) AS g
            )
        """, (outreach_rows,)).fetchone()
        attempts = conn.execute("""
            SELECT count(*) FROM outreach_delivery_attempts
            WHERE message_id IN (
                SELECT md5('message-' || g)::uuid
                FROM generate_series(1, %s) AS g
            )
        """, (outreach_rows,)).fetchone()[0]
        pre_snapshot_producer = conn.execute("""
            SELECT
              count(*) FILTER (WHERE m.status = 'outcome_unknown'),
              count(*) FILTER (WHERE a.message_id IS NOT NULL),
              count(*)
            FROM outreach_messages AS m
            LEFT JOIN outreach_delivery_attempts AS a ON a.message_id = m.id
            WHERE m.id IN (
                SELECT md5('pre-producer-message-' || g)::uuid
                FROM generate_series(1, %s) AS g
            )
        """, (pre_snapshot_producer_writes,)).fetchone()
        leases = conn.execute("""
            SELECT count(*) FROM outreach_messages
            WHERE id IN (
                SELECT md5('late-message-' || g)::uuid
                FROM generate_series(900001, 900025) AS g
            ) AND status = 'sending' AND delivery_lease_expires_at IS NOT NULL
        """).fetchone()[0]
        producer_rows = conn.execute("""
            SELECT
              count(*) AS total,
              count(*) FILTER (WHERE m.status = 'outcome_unknown') AS classified,
              count(*) FILTER (WHERE m.status = 'sending') AS still_sending,
              count(*) FILTER (WHERE m.status = 'outcome_unknown' AND a.message_id IS NULL) AS missing_attempt,
              count(*) FILTER (WHERE m.status = 'sending' AND a.message_id IS NOT NULL) AS unexpected_attempt,
              count(*) FILTER (
                WHERE m.status = 'sending' AND m.delivery_lease_expires_at IS NULL
              ) AS missing_lease
            FROM outreach_messages AS m
            LEFT JOIN outreach_delivery_attempts AS a ON a.message_id = m.id
            WHERE m.id IN (
                SELECT md5('producer-message-' || g)::uuid
                FROM generate_series(1, %s) AS g
            )
        """, (producer_writes,)).fetchone() if producer_writes else (0, 0, 0, 0, 0, 0)
        overlap_constraint = conn.execute("""
            SELECT count(*) FROM pg_constraint
            WHERE conname = 'ex_appointment_slots_no_staff_overlap'
              AND contype = 'x'
        """).fetchone()[0]
        indexes = conn.execute("""
            SELECT
              to_regclass('public.ix_businesses_tenant_id') IS NULL,
              to_regclass('public.ix_contact_channel_consents_lookup') IS NULL,
              to_regclass('public.uq_businesses_tenant_id') IS NOT NULL,
              to_regclass('public.uq_contact_channel_consent_scope') IS NOT NULL
        """).fetchone()
        outreach_indexes_valid = conn.execute("""
            SELECT count(*) = 2 AND bool_and(indisvalid)
            FROM pg_index
            WHERE indexrelid IN (
                to_regclass('public.ix_outreach_messages_status'),
                to_regclass('public.ix_outreach_delivery_attempts_scope_created')
            )
        """).fetchone()[0]

    if assignments != (3, 3):
        raise AssertionError(f"tenant assignment backfill mismatch: {assignments}")
    if defaults != (1, 1, 1):
        raise AssertionError(f"default-business backfill mismatch: {defaults}")
    if outreach != (outreach_rows, 0, outreach_rows):
        raise AssertionError(f"legacy sending classification mismatch: {outreach}")
    if attempts != outreach_rows:
        raise AssertionError(f"delivery-attempt backfill mismatch: {attempts}")
    if pre_snapshot_producer != (
        pre_snapshot_producer_writes,
        pre_snapshot_producer_writes,
        pre_snapshot_producer_writes,
    ):
        raise AssertionError(
            f"pre-snapshot producer rows were not classified with attempt ledger: {pre_snapshot_producer}"
        )
    if leases != 25:
        raise AssertionError(f"post-0043 lease backfill mismatch: {leases}")
    _assert_producer_rows(producer_rows, producer_writes)
    if overlap_constraint != 1:
        raise AssertionError("booking exclusion constraint is missing")
    if indexes != (True, True, True, True):
        raise AssertionError(f"0046 index/unique-constraint state mismatch: {indexes}")
    if not outreach_indexes_valid:
        raise AssertionError("0043 concurrent indexes are missing or invalid after retry")

    # Exercise final application ORM mappings against the migrated schema.
    from sqlalchemy import create_engine
    engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1))
    with Session(engine) as session:
        session.exec(select(Tenant)).all()
        session.exec(select(Business)).all()
        session.exec(select(OutreachMessage)).all()
    engine.dispose()

    return {
        "tenant_assignments": "PASS",
        "single_multi_zero_business_defaults": "PASS",
        "legacy_sending_to_outcome_unknown": "PASS",
        "concurrent_producer_rows_accounted_for": "PASS",
        "concurrent_producer_rows_classified_by_0043": int(producer_rows[1]),
        "concurrent_producer_rows_left_sending_for_0044": int(producer_rows[2]),
        "pre_snapshot_producer_rows_classified": int(pre_snapshot_producer[0]),
        "delivery_attempt_rows": int(attempts),
        "post_0043_sending_leases": int(leases),
        "0043_concurrent_indexes_valid_after_interruption": "PASS",
        "booking_exclusion_constraint": "PASS",
        "0046_redundant_indexes_removed_unique_constraints_preserved": "PASS",
        "final_application_orm_smoke": "PASS",
    }


def run(outreach_rows: int, producer_writes: int) -> dict[str, object]:
    dsn = _dsn()
    config = Config("alembic.ini")
    with _connect(dsn) as conn:
        existing = conn.execute("""
            SELECT to_regclass('public.alembic_version')
        """).fetchone()[0]
        if existing is not None:
            raise RuntimeError("Database is not fresh; refusing to reuse a non-disposable schema")

    command.upgrade(config, START)
    _seed_base(dsn, outreach_rows)
    _seed_invalid_outreach_status_index(dsn)
    pre_snapshot_producer_writes = 25
    _seed_pre_0043_producer_rows(dsn, pre_snapshot_producer_writes)

    revisions = []
    for revision in TARGETS:
        if revision == "0044_outreach_delivery_leases":
            _seed_post_0043_sending_rows(dsn)
        revisions.append(_measure_revision(
            dsn, config, revision,
            producer_writes if revision == "0043_outreach_provider_outcomes" else 0,
        ))

    checks = _assert_data(
        dsn, outreach_rows, producer_writes, pre_snapshot_producer_writes
    )
    return {
        "start_revision": START,
        "target_revision": TARGETS[-1],
        "synthetic_legacy_sending_rows": outreach_rows,
        "synthetic_invalid_index_recovery_exercised": True,
        "synthetic_pre_snapshot_producer_writes": pre_snapshot_producer_writes,
        "synthetic_concurrent_producer_writes": producer_writes,
        "synthetic_post_0043_sending_rows": 25,
        "revision_measurements": revisions,
        "data_and_compatibility_checks": checks,
        "note": "Disposable PostgreSQL only. Synthetic data; no production or staging access.",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--outreach-rows", type=int, default=10_000)
    parser.add_argument("--producer-writes", type=int, default=250)
    args = parser.parse_args()
    if args.outreach_rows < 1000 or args.outreach_rows > 500_000:
        raise SystemExit("--outreach-rows must be between 1000 and 500000")
    if args.producer_writes < 0 or args.producer_writes > 10_000:
        raise SystemExit("--producer-writes must be between 0 and 10000")
    print(json.dumps(run(args.outreach_rows, args.producer_writes), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
