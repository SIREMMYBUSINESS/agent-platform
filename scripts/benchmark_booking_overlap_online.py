from __future__ import annotations

import argparse
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg import errors
from psycopg import sql


def _dsn() -> str:
    value = os.environ["POSTGRES_TEST_DATABASE_URL"]
    return value.replace("postgresql+psycopg://", "postgresql://", 1)


def _schema_name() -> str:
    return "booking_overlap_rehearsal_" + uuid.uuid4().hex[:12]


def _qualified(schema: str, name: str) -> str:
    return f'"{schema}"."{name}"'


def _create_table(conn: psycopg.Connection, schema: str, name: str) -> None:
    conn.execute(sql.SQL("""
        CREATE TABLE {} (
            id uuid PRIMARY KEY,
            tenant_id text NOT NULL,
            business_id text NOT NULL,
            staff_id uuid NOT NULL,
            starts_at timestamptz NOT NULL,
            ends_at timestamptz NOT NULL,
            buffer_before_minutes integer NOT NULL DEFAULT 0,
            buffer_after_minutes integer NOT NULL DEFAULT 0,
            status text NOT NULL CHECK (status IN ('available','reserved','booked')),
            CHECK (ends_at > starts_at),
            CHECK (buffer_before_minutes >= 0 AND buffer_after_minutes >= 0)
        )
    """).format(sql.Identifier(schema, name)))


def _seed(conn: psycopg.Connection, schema: str, name: str, rows: int) -> None:
    conn.execute(sql.SQL("""
        INSERT INTO {} (
            id, tenant_id, business_id, staff_id, starts_at, ends_at,
            buffer_before_minutes, buffer_after_minutes, status
        )
        SELECT
            md5(g::text)::uuid,
            'rehearsal-tenant',
            'rehearsal-business',
            md5((g %% 1000)::text)::uuid,
            timestamptz '2030-01-01 00:00:00+00'
                + ((g / 1000) * interval '60 minutes'),
            timestamptz '2030-01-01 00:00:00+00'
                + ((g / 1000) * interval '60 minutes')
                + interval '30 minutes',
            0, 0,
            CASE WHEN g %% 5 = 0 THEN 'available' ELSE 'booked' END
        FROM generate_series(1, %s) AS series(g)
    """).format(sql.Identifier(schema, name)), (rows,))


def _range_expression(alias: str | None = None) -> str:
    p = f"{alias}." if alias else ""
    return (
        "tsrange("
        f"({p}starts_at AT TIME ZONE 'UTC') - {p}buffer_before_minutes * INTERVAL '1 minute', "
        f"({p}ends_at AT TIME ZONE 'UTC') + {p}buffer_after_minutes * INTERVAL '1 minute', "
        "'[)')"
    )


def _create_candidate_index(dsn: str, schema: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")
        conn.execute(
            f"CREATE INDEX CONCURRENTLY ix_overlap_guard_lookup "
            f"ON {_qualified(schema, 'online_slots')} USING gist "
            f"(tenant_id, business_id, staff_id, ({_range_expression()})) "
            "WHERE status IN ('reserved','booked')"
        )


def _install_candidate_trigger(conn: psycopg.Connection, schema: str) -> None:
    table = _qualified(schema, "online_slots")
    function = _qualified(schema, "guard_appointment_slot_overlap")
    conn.execute(sql.SQL("""
        CREATE FUNCTION {}() RETURNS trigger
        LANGUAGE plpgsql AS $body$
        DECLARE
            v_lock bigint;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'booking overlap guard requires READ COMMITTED isolation'
                    USING ERRCODE = '25000';
            END IF;

            FOR v_lock IN
                SELECT DISTINCT lock_key
                FROM unnest(ARRAY[
                    CASE
                        WHEN TG_OP <> 'INSERT' AND OLD.status IN ('reserved','booked')
                        THEN hashtextextended(
                            OLD.tenant_id || chr(31) || OLD.business_id || chr(31) || OLD.staff_id::text, 0
                        )
                    END,
                    CASE
                        WHEN TG_OP <> 'DELETE' AND NEW.status IN ('reserved','booked')
                        THEN hashtextextended(
                            NEW.tenant_id || chr(31) || NEW.business_id || chr(31) || NEW.staff_id::text, 0
                        )
                    END
                ]) AS keys(lock_key)
                WHERE lock_key IS NOT NULL
                ORDER BY lock_key
            LOOP
                PERFORM pg_advisory_xact_lock(v_lock);
            END LOOP;

            IF TG_OP <> 'DELETE' AND NEW.status IN ('reserved','booked') THEN
                IF EXISTS (
                    SELECT 1
                    FROM {table} AS existing
                    WHERE existing.tenant_id = NEW.tenant_id
                      AND existing.business_id = NEW.business_id
                      AND existing.staff_id = NEW.staff_id
                      AND existing.id IS DISTINCT FROM NEW.id
                      AND existing.status IN ('reserved','booked')
                      AND {existing_range} && {new_range}
                ) THEN
                    RAISE EXCEPTION 'appointment slot overlaps an existing occupied slot'
                        USING ERRCODE = '23P01';
                END IF;
            END IF;

            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END
        $body$
    """).format(
        sql.Identifier(schema, "guard_appointment_slot_overlap"),
        table=sql.SQL(table),
        existing_range=sql.SQL(_range_expression("existing")),
        new_range=sql.SQL(_range_expression("NEW")),
    ))
    conn.execute(sql.SQL("""
        CREATE TRIGGER trg_guard_appointment_slot_overlap
        BEFORE INSERT OR UPDATE OR DELETE ON {}
        FOR EACH ROW EXECUTE FUNCTION {}()
    """).format(sql.SQL(table), sql.SQL(function)))


def _insert_one(dsn: str, schema: str, staff: uuid.UUID, starts: str) -> float:
    started = time.perf_counter()
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute(
                sql.SQL("""
                    INSERT INTO {} (
                        id, tenant_id, business_id, staff_id, starts_at, ends_at, status
                    ) VALUES (%s, 'rehearsal-tenant', 'rehearsal-business', %s, %s, %s::timestamptz + interval '30 minutes', 'booked')
                """).format(sql.Identifier(schema, "online_slots")),
                (uuid.uuid4(), staff, starts),
            )
        return time.perf_counter() - started
    except errors.ExclusionViolation:
        return time.perf_counter() - started
    except errors.RaiseException:
        return time.perf_counter() - started


def _baseline_lock_test(dsn: str, schema: str) -> dict[str, float]:
    table = _qualified(schema, "baseline_slots")
    ready = threading.Event()
    finished: list[float] = []

    def writer() -> None:
        with psycopg.connect(dsn) as conn:
            ready.set()
            started = time.perf_counter()
            conn.execute(
                sql.SQL("""
                    INSERT INTO {} (
                        id, tenant_id, business_id, staff_id, starts_at, ends_at, status
                    ) VALUES (%s, 'rehearsal-tenant', 'rehearsal-business', %s,
                              '2040-01-01 00:00:00+00', '2040-01-01 00:30:00+00', 'booked')
                """).format(sql.SQL(table)),
                (uuid.uuid4(), uuid.uuid4()),
            )
            finished.append(time.perf_counter() - started)

    with psycopg.connect(dsn) as ddl:
        ddl.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(sql.SQL(table)))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(writer)
            ready.wait(timeout=5)
            time.sleep(0.25)
            started = time.perf_counter()
            ddl.execute(sql.SQL("""
                ALTER TABLE {} ADD CONSTRAINT ex_rehearsal_no_overlap
                EXCLUDE USING gist (
                    tenant_id WITH =,
                    business_id WITH =,
                    staff_id WITH =,
                    ({}) WITH &&
                ) WHERE (status IN ('reserved','booked'))
            """).format(sql.SQL(table), sql.SQL(_range_expression())))
            ddl.commit()
            future.result(timeout=60)
    return {
        "exclusion_index_build_seconds": time.perf_counter() - started,
        "blocked_writer_seconds": finished[0],
    }


def run(rows: int) -> dict[str, object]:
    dsn = _dsn()
    schema = _schema_name()
    with psycopg.connect(dsn) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        _create_table(conn, schema, "baseline_slots")
        _create_table(conn, schema, "online_slots")
        _seed(conn, schema, "baseline_slots", rows)
        _seed(conn, schema, "online_slots", rows)

    try:
        baseline = _baseline_lock_test(dsn, schema)

        # Concurrent index build while a separate connection continues writing.
        writer_latencies: list[float] = []
        writer_errors: list[str] = []
        stop = threading.Event()

        def concurrent_writer() -> None:
            i = 0
            while not stop.is_set() and i < 40:
                try:
                    latency = _insert_one(
                        dsn, schema, uuid.uuid5(uuid.NAMESPACE_DNS, f"index-writer-{i}"),
                        f"2041-01-{(i % 27) + 1:02d} 00:00:00+00",
                    )
                    writer_latencies.append(latency)
                except Exception as exc:  # benchmark reports, rather than hides, writer errors
                    writer_errors.append(type(exc).__name__)
                i += 1
                time.sleep(0.02)

        thread = threading.Thread(target=concurrent_writer, daemon=True)
        thread.start()
        index_started = time.perf_counter()
        _create_candidate_index(dsn, schema)
        index_seconds = time.perf_counter() - index_started
        stop.set()
        thread.join(timeout=30)

        with psycopg.connect(dsn) as conn:
            _install_candidate_trigger(conn, schema)

        # Two simultaneous inserts for the same occupied interval: exactly one must win.
        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def competing_insert(slot_id: int) -> None:
            staff = uuid.uuid5(uuid.NAMESPACE_DNS, "same-staff")
            barrier.wait(timeout=10)
            try:
                with psycopg.connect(dsn) as conn:
                    conn.execute(
                        sql.SQL("""
                            INSERT INTO {} (
                                id, tenant_id, business_id, staff_id, starts_at, ends_at, status
                            ) VALUES (%s, 'rehearsal-tenant', 'rehearsal-business', %s,
                                      '2042-01-01 00:00:00+00', '2042-01-01 00:30:00+00', 'booked')
                        """).format(sql.Identifier(schema, "online_slots")),
                        (uuid.uuid5(uuid.NAMESPACE_DNS, f"race-{slot_id}"), staff),
                    )
                outcomes.append("accepted")
            except errors.ExclusionViolation:
                outcomes.append("rejected_overlap")
            except errors.RaiseException:
                outcomes.append("rejected_overlap")

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(competing_insert, i) for i in range(2)]
            for future in futures:
                future.result(timeout=30)

        if sorted(outcomes) != ["accepted", "rejected_overlap"]:
            raise AssertionError(f"concurrent overlap guard failed: {outcomes}")

        latencies = sorted(writer_latencies)
        p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else None
        return {
            "synthetic_rows_per_table": rows,
            "baseline": baseline,
            "concurrent_gist_index": {
                "build_seconds": index_seconds,
                "concurrent_writer_count": len(writer_latencies),
                "writer_p95_seconds": p95,
                "writer_errors": writer_errors,
            },
            "trigger_guard": {
                "concurrent_same_interval_outcomes": sorted(outcomes),
                "correctness": "PASS",
            },
            "note": "Synthetic rehearsal only; not production data or production migration execution.",
        }
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=int(os.getenv("BOOKING_REHEARSAL_ROWS", "200000")))
    args = parser.parse_args()
    if args.rows < 1000:
        raise SystemExit("--rows must be at least 1000 for a meaningful rehearsal")
    print(json.dumps(run(args.rows), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
