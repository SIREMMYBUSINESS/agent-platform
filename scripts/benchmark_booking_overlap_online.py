from __future__ import annotations

import argparse
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg import errors, sql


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


def _create_candidate_index(dsn: str, schema: str, index_name: str = "ix_overlap_guard_lookup") -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")
        conn.execute(
            sql.SQL("""
                CREATE INDEX CONCURRENTLY {} ON {} USING gist
                (tenant_id, business_id, staff_id, ({}))
                WHERE status IN ('reserved','booked')
            """).format(
                sql.Identifier(index_name),
                sql.Identifier(schema, "online_slots"),
                sql.SQL(_range_expression()),
            )
        )


def _install_candidate_trigger(conn: psycopg.Connection, schema: str) -> None:
    table = sql.Identifier(schema, "online_slots")
    function = sql.Identifier(schema, "guard_appointment_slot_overlap")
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
        function,
        table=table,
        existing_range=sql.SQL(_range_expression("existing")),
        new_range=sql.SQL(_range_expression("NEW")),
    ))
    conn.execute(sql.SQL("""
        CREATE TRIGGER trg_guard_appointment_slot_overlap
        BEFORE INSERT OR UPDATE OR DELETE ON {}
        FOR EACH ROW EXECUTE FUNCTION {}()
    """).format(table, function))


def _insert_one(dsn: str, schema: str, staff: uuid.UUID, starts: str) -> float:
    started = time.perf_counter()
    with psycopg.connect(dsn) as conn:
        conn.execute(
            sql.SQL("""
                INSERT INTO {} (
                    id, tenant_id, business_id, staff_id, starts_at, ends_at, status
                ) VALUES (
                    %s, 'rehearsal-tenant', 'rehearsal-business', %s,
                    %s::timestamptz, %s::timestamptz + interval '30 minutes', 'booked'
                )
            """).format(sql.Identifier(schema, "online_slots")),
            (uuid.uuid4(), staff, starts, starts),
        )
    return time.perf_counter() - started


def _baseline_lock_test(dsn: str, schema: str) -> dict[str, float]:
    table = sql.Identifier(schema, "baseline_slots")
    ready = threading.Event()
    finished: list[float] = []

    def writer() -> None:
        with psycopg.connect(dsn) as conn:
            ready.set()
            started = time.perf_counter()
            conn.execute(sql.SQL("""
                INSERT INTO {} (
                    id, tenant_id, business_id, staff_id, starts_at, ends_at, status
                ) VALUES (%s, 'rehearsal-tenant', 'rehearsal-business', %s,
                          '2040-01-01 00:00:00+00', '2040-01-01 00:30:00+00', 'booked')
            """).format(table), (uuid.uuid4(), uuid.uuid4()))
            finished.append(time.perf_counter() - started)

    with psycopg.connect(dsn) as ddl:
        ddl.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(table))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(writer)
            if not ready.wait(timeout=5):
                raise TimeoutError("baseline writer did not reach the table lock")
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
            """).format(table, sql.SQL(_range_expression())))
            ddl.commit()
            future.result(timeout=60)
    return {
        "exclusion_index_build_seconds": time.perf_counter() - started,
        "blocked_writer_seconds": finished[0],
    }


def _concurrent_index_writer_test(dsn: str, schema: str) -> dict[str, object]:
    barrier = threading.Barrier(9)
    completed_at: list[float] = []
    latencies: list[float] = []
    errors_seen: list[str] = []

    def writer(i: int) -> None:
        barrier.wait(timeout=20)
        try:
            latency = _insert_one(
                dsn, schema,
                uuid.uuid5(uuid.NAMESPACE_DNS, f"index-writer-{i}"),
                f"2041-01-{(i % 27) + 1:02d} 00:00:00+00",
            )
            latencies.append(latency)
            completed_at.append(time.perf_counter())
        except Exception as exc:
            errors_seen.append(f"{type(exc).__name__}: {exc}")
            raise

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(writer, i) for i in range(8)]
        barrier.wait(timeout=20)
        index_started = time.perf_counter()
        _create_candidate_index(dsn, schema)
        index_finished = time.perf_counter()
        for future in futures:
            future.result(timeout=60)

    completed_during_build = sum(index_started <= stamp <= index_finished for stamp in completed_at)
    if errors_seen:
        raise AssertionError(f"concurrent writer failures: {errors_seen}")
    if len(completed_at) != 8:
        raise AssertionError(f"expected 8 successful concurrent writes, got {len(completed_at)}")
    if completed_during_build < 1:
        raise AssertionError("no concurrent writer completed during CREATE INDEX CONCURRENTLY")

    sorted_latencies = sorted(latencies)
    p95 = sorted_latencies[min(len(sorted_latencies) - 1, int(len(sorted_latencies) * 0.95))]
    return {
        "successful_writes": len(completed_at),
        "writes_completed_during_index_build": completed_during_build,
        "writer_errors": errors_seen,
        "index_build_seconds": index_finished - index_started,
        "writer_p95_seconds": p95,
    }


def _expect_overlap_rejection(operation, description: str) -> None:
    try:
        operation()
    except psycopg.Error as exc:
        if exc.sqlstate == "23P01":
            return
        raise
    raise AssertionError(f"{description}: overlapping occupied slot was not rejected")


def _correctness_test(dsn: str, schema: str) -> dict[str, object]:
    table = sql.Identifier(schema, "online_slots")
    tenant = "rehearsal-tenant"
    business = "rehearsal-business"
    staff_a = uuid.uuid5(uuid.NAMESPACE_DNS, "correctness-staff-a")
    staff_b = uuid.uuid5(uuid.NAMESPACE_DNS, "correctness-staff-b")
    ids = {name: uuid.uuid4() for name in ("base", "available", "move", "target", "status")}
    checks: list[str] = []

    def insert(slot_id, staff, start, end, status):
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("""
                INSERT INTO {} (id, tenant_id, business_id, staff_id, starts_at, ends_at, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """).format(table), (slot_id, tenant, business, staff, start, end, status))

    def update(slot_id, **fields):
        allowed = {"staff_id", "starts_at", "ends_at", "status", "business_id"}
        if not fields or set(fields) - allowed:
            raise ValueError("unsupported correctness-test update")
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = %s").format(sql.Identifier(key)) for key in fields
        )
        with psycopg.connect(dsn) as conn:
            conn.execute(
                sql.SQL("UPDATE {} SET {} WHERE id = %s").format(table, assignments),
                (*fields.values(), slot_id),
            )

    def delete(slot_id):
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("DELETE FROM {} WHERE id = %s").format(table), (slot_id,))

    insert(ids["base"], staff_a, "2043-01-01 00:00+00", "2043-01-01 00:30+00", "booked")
    _expect_overlap_rejection(
        lambda: insert(uuid.uuid4(), staff_a, "2043-01-01 00:15+00", "2043-01-01 00:45+00", "booked"),
        "overlapping insert",
    )
    checks.append("insert_overlap_rejected")

    insert(ids["available"], staff_a, "2043-01-01 01:00+00", "2043-01-01 01:30+00", "available")
    update(ids["available"], status="booked")
    _expect_overlap_rejection(
        lambda: update(ids["available"], starts_at="2043-01-01 00:10+00", ends_at="2043-01-01 00:40+00"),
        "update into occupied overlap",
    )
    checks.append("status_transition_and_update_overlap_rejected")

    insert(ids["target"], staff_b, "2043-01-01 03:00+00", "2043-01-01 03:30+00", "booked")
    insert(ids["move"], staff_a, "2043-01-01 02:00+00", "2043-01-01 02:30+00", "booked")
    _expect_overlap_rejection(
        lambda: update(ids["move"], staff_id=staff_b, starts_at="2043-01-01 03:10+00", ends_at="2043-01-01 03:40+00"),
        "staff reassignment into occupied overlap",
    )
    checks.append("staff_reassignment_overlap_rejected")

    update(ids["available"], status="available")
    insert(ids["status"], staff_a, "2043-01-01 01:00+00", "2043-01-01 01:30+00", "booked")
    delete(ids["status"])
    insert(uuid.uuid4(), staff_a, "2043-01-01 01:00+00", "2043-01-01 01:30+00", "booked")
    checks.append("status_release_and_delete_free_slot")

    with psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        try:
            conn.execute(sql.SQL("""
                INSERT INTO {} (id, tenant_id, business_id, staff_id, starts_at, ends_at, status)
                VALUES (%s, %s, %s, %s, '2044-01-01 00:00+00', '2044-01-01 00:30+00', 'booked')
            """).format(table), (uuid.uuid4(), tenant, business, staff_a))
        except psycopg.Error as exc:
            if exc.sqlstate != "25000":
                raise
            checks.append("repeatable_read_rejected")
        else:
            raise AssertionError("REPEATABLE READ transaction was not rejected")

    return {"checks": checks, "correctness": "PASS"}



def _concurrent_booking_race_test(dsn: str, schema: str) -> dict[str, object]:
    table = sql.Identifier(schema, "online_slots")
    staff = uuid.uuid5(uuid.NAMESPACE_DNS, "repeated-race-staff")
    results: list[dict[str, str]] = []

    def race_once(round_number: int) -> dict[str, str]:
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        start = f"2045-01-{round_number:02d} 00:00+00"

        def contender(contender_number: int) -> None:
            barrier.wait(timeout=15)
            try:
                with psycopg.connect(dsn) as conn:
                    conn.execute(sql.SQL("""
                        INSERT INTO {} (
                            id, tenant_id, business_id, staff_id, starts_at, ends_at, status
                        ) VALUES (%s, 'rehearsal-tenant', 'rehearsal-business', %s,
                                  %s::timestamptz, %s::timestamptz + interval '30 minutes', 'booked')
                    """).format(table), (
                        uuid.uuid5(uuid.NAMESPACE_DNS, f"race-{round_number}-{contender_number}"),
                        staff, start, start,
                    ))
                outcomes.append("accepted")
            except psycopg.Error as exc:
                if exc.sqlstate == "23P01":
                    outcomes.append("rejected_overlap")
                else:
                    raise

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contender, i) for i in range(2)]
            for future in futures:
                future.result(timeout=30)
        if sorted(outcomes) != ["accepted", "rejected_overlap"]:
            raise AssertionError(
                f"concurrent booking race {round_number} had unexpected outcomes: {outcomes}"
            )
        return {"round": str(round_number), "result": "one_accepted_one_rejected"}

    for round_number in range(1, 6):
        results.append(race_once(round_number))
    return {"rounds": len(results), "results": results, "correctness": "PASS"}


def _plan_contains_index(plan: object, index_name: str) -> bool:
    if isinstance(plan, dict):
        if plan.get("Index Name") == index_name:
            return True
        return any(_plan_contains_index(value, index_name) for value in plan.values())
    if isinstance(plan, list):
        return any(_plan_contains_index(value, index_name) for value in plan)
    return False


def _query_plan_test(dsn: str, schema: str) -> dict[str, object]:
    # Match the trigger's equality prefix and range-overlap expression. Keep
    # the planner's normal settings: the test must prove the candidate index
    # is selected, not force it with enable_seqscan=off.
    query = sql.SQL("""
        EXPLAIN (FORMAT JSON)
        SELECT id
        FROM {}
        WHERE tenant_id = %s
          AND business_id = %s
          AND staff_id = %s
          AND status IN ('reserved','booked')
          AND {} && tsrange(
              timestamptz '2030-01-01 00:00:00+00' AT TIME ZONE 'UTC',
              timestamptz '2030-01-01 00:30:00+00' AT TIME ZONE 'UTC',
              '[)'
          )
    """).format(
        sql.Identifier(schema, "online_slots"),
        sql.SQL(_range_expression()),
    )
    with psycopg.connect(dsn) as conn:
        # Use a real seeded staff key, then a narrow time range. Analyze to give
        # the planner real statistics rather than relying on an empty-key estimate.
        conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(schema, "online_slots")))
        staff = conn.execute(sql.SQL("SELECT staff_id FROM {} ORDER BY id LIMIT 1").format(
            sql.Identifier(schema, "online_slots")
        )).fetchone()[0]
        row = conn.execute(query, (
            "rehearsal-tenant", "rehearsal-business", staff,
        )).fetchone()
    plan = row[0][0]["Plan"]
    if not _plan_contains_index(plan, "ix_overlap_guard_lookup"):
        raise AssertionError(
            "overlap lookup EXPLAIN did not select ix_overlap_guard_lookup; "
            f"top-level plan node was {plan.get('Node Type')}"
        )
    return {"candidate_index_selected": True, "plan_node": plan.get("Node Type")}


def _concurrent_mutation_race_test(dsn: str, schema: str) -> dict[str, object]:
    table = sql.Identifier(schema, "online_slots")
    tenant, business = "rehearsal-tenant", "rehearsal-business"
    checks: list[str] = []

    def insert(slot_id, staff, start, status="booked"):
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("""
                INSERT INTO {} (id, tenant_id, business_id, staff_id, starts_at, ends_at, status)
                VALUES (%s, %s, %s, %s, %s::timestamptz,
                        %s::timestamptz + interval '30 minutes', %s)
            """).format(table), (slot_id, tenant, business, staff, start, start, status))

    def run_pair(label, operations, expected):
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        errors_seen: list[str] = []

        def contender(operation):
            try:
                with psycopg.connect(dsn) as conn:
                    barrier.wait(timeout=20)
                    operation(conn)
                outcomes.append("accepted")
            except psycopg.Error as exc:
                if exc.sqlstate == "23P01":
                    outcomes.append("rejected_overlap")
                else:
                    errors_seen.append(f"{type(exc).__name__}/{exc.sqlstate}")
                    raise
            except Exception as exc:
                errors_seen.append(type(exc).__name__)
                raise

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contender, op) for op in operations]
            for future in futures:
                future.result(timeout=45)
        if errors_seen or sorted(outcomes) != sorted(expected):
            raise AssertionError(
                f"{label} race unexpected outcomes: {outcomes}; errors={errors_seen}"
            )
        return outcomes

    def assert_no_overlap(staff, start, expected_count=None):
        with psycopg.connect(dsn) as conn:
            count = conn.execute(sql.SQL("""
                SELECT count(*)
                FROM {}
                WHERE tenant_id = %s AND business_id = %s AND staff_id = %s
                  AND status IN ('reserved','booked')
                  AND {} && tsrange(
                      %s::timestamptz AT TIME ZONE 'UTC',
                      (%s::timestamptz + interval '30 minutes') AT TIME ZONE 'UTC',
                      '[)'
                  )
            """).format(table, sql.SQL(_range_expression())), (
                tenant, business, staff, start, start,
            )).fetchone()[0]
        if count > 1 or (expected_count is not None and count != expected_count):
            raise AssertionError(
                f"final invariant failed for {staff} at {start}: occupied_count={count}"
            )
        return count

    # Two existing rows race to the same occupied interval via UPDATE.
    staff = uuid.uuid5(uuid.NAMESPACE_DNS, "mutation-update-staff")
    ids = [uuid.uuid4(), uuid.uuid4()]
    for i, slot_id in enumerate(ids):
        insert(slot_id, staff, f"2046-01-01 0{i}:00+00")
    target = "2046-01-01 05:00+00"
    outcomes = run_pair("concurrent UPDATE", [
        lambda conn, sid=sid: conn.execute(sql.SQL(
            "UPDATE {} SET starts_at=%s, ends_at=%s::timestamptz + interval '30 minutes' WHERE id=%s"
        ).format(table), (target, target, sid))
        for sid in ids
    ], ["accepted", "rejected_overlap"])
    assert_no_overlap(staff, target, 1)
    checks.append("concurrent_update_one_winner")

    # Two rows are reassigned to the same destination staff and interval.
    source_staff = [uuid.uuid5(uuid.NAMESPACE_DNS, f"mutation-reassign-source-{i}") for i in range(2)]
    destination = uuid.uuid5(uuid.NAMESPACE_DNS, "mutation-reassign-destination")
    reassign_ids = [uuid.uuid4(), uuid.uuid4()]
    for i, slot_id in enumerate(reassign_ids):
        insert(slot_id, source_staff[i], f"2046-01-02 0{i}:00+00")
    target = "2046-01-02 05:00+00"
    run_pair("concurrent staff reassignment", [
        lambda conn, sid=sid: conn.execute(sql.SQL(
            "UPDATE {} SET staff_id=%s, starts_at=%s, ends_at=%s::timestamptz + interval '30 minutes' WHERE id=%s"
        ).format(table), (destination, target, target, sid))
        for sid in reassign_ids
    ], ["accepted", "rejected_overlap"])
    assert_no_overlap(destination, target, 1)
    checks.append("concurrent_staff_reassignment_one_winner")

    # Two rows in distinct businesses race to the same destination business,
    # staff member, and occupied interval.
    business_staff = uuid.uuid5(uuid.NAMESPACE_DNS, "mutation-business-staff")
    source_businesses = ["rehearsal-business-source-a", "rehearsal-business-source-b"]
    destination_business = "rehearsal-business-destination"
    business_ids = [uuid.uuid4(), uuid.uuid4()]
    for i, slot_id in enumerate(business_ids):
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("""
                INSERT INTO {} (id, tenant_id, business_id, staff_id, starts_at, ends_at, status)
                VALUES (%s,%s,%s,%s,%s::timestamptz,
                        %s::timestamptz + interval '30 minutes','booked')
            """).format(table), (
                slot_id, tenant, source_businesses[i], business_staff,
                f"2046-01-05 0{i}:00+00", f"2046-01-05 0{i}:00+00",
            ))
    target = "2046-01-05 05:00+00"
    run_pair("concurrent business reassignment", [
        lambda conn, sid=sid: conn.execute(sql.SQL(
            "UPDATE {} SET business_id=%s, starts_at=%s, ends_at=%s::timestamptz + interval '30 minutes' WHERE id=%s"
        ).format(table), (destination_business, target, target, sid))
        for sid in business_ids
    ], ["accepted", "rejected_overlap"])
    with psycopg.connect(dsn) as conn:
        business_count = conn.execute(sql.SQL("""
            SELECT count(*) FROM {}
            WHERE tenant_id=%s AND business_id=%s AND staff_id=%s
              AND status IN ('reserved','booked')
              AND {} && tsrange(
                  %s::timestamptz AT TIME ZONE 'UTC',
                  (%s::timestamptz + interval '30 minutes') AT TIME ZONE 'UTC',
                  '[)'
              )
        """).format(table, sql.SQL(_range_expression())), (
            tenant, destination_business, business_staff, target, target,
        )).fetchone()[0]
    if business_count != 1:
        raise AssertionError(f"business reassignment race final occupied count was {business_count}")
    checks.append("concurrent_business_reassignment_one_winner")

    # Two available rows concurrently transition to booked at the same time.
    status_staff = uuid.uuid5(uuid.NAMESPACE_DNS, "mutation-status-staff")
    status_ids = [uuid.uuid4(), uuid.uuid4()]
    for i, slot_id in enumerate(status_ids):
        insert(slot_id, status_staff, f"2046-01-03 0{i}:00+00", "available")
    target = "2046-01-03 05:00+00"
    run_pair("concurrent status transition", [
        lambda conn, sid=sid: conn.execute(sql.SQL(
            "UPDATE {} SET starts_at=%s, ends_at=%s::timestamptz + interval '30 minutes', status='booked' WHERE id=%s"
        ).format(table), (target, target, sid))
        for sid in status_ids
    ], ["accepted", "rejected_overlap"])
    assert_no_overlap(status_staff, target, 1)
    checks.append("concurrent_status_transition_one_winner")

    # Race DELETE of an occupied row against an INSERT into the released slot.
    # The insert may conservatively reject on its statement snapshot or commit
    # after the delete; either result is safe, and the delete must succeed.
    delete_staff = uuid.uuid5(uuid.NAMESPACE_DNS, "mutation-delete-staff")
    old_id, new_id = uuid.uuid4(), uuid.uuid4()
    target = "2046-01-04 05:00+00"
    insert(old_id, delete_staff, target)
    delete_barrier = threading.Barrier(2)
    delete_outcomes: list[str] = []

    def delete_old(conn):
        delete_barrier.wait(timeout=20)
        conn.execute(sql.SQL("DELETE FROM {} WHERE id=%s").format(table), (old_id,))
        delete_outcomes.append("deleted")

    def insert_replacement(conn):
        delete_barrier.wait(timeout=20)
        try:
            conn.execute(sql.SQL("""
                INSERT INTO {} (id, tenant_id, business_id, staff_id, starts_at, ends_at, status)
                VALUES (%s,%s,%s,%s,%s::timestamptz,
                        %s::timestamptz + interval '30 minutes','booked')
            """).format(table), (new_id, tenant, business, delete_staff, target, target))
            delete_outcomes.append("inserted")
        except psycopg.Error as exc:
            if exc.sqlstate == "23P01":
                delete_outcomes.append("insert_rejected_overlap")
            else:
                raise

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(lambda: _with_connection(dsn, delete_old)),
            pool.submit(lambda: _with_connection(dsn, insert_replacement)),
        ]
        for future in futures:
            future.result(timeout=45)
    if "deleted" not in delete_outcomes or not (
        "inserted" in delete_outcomes or "insert_rejected_overlap" in delete_outcomes
    ):
        raise AssertionError(f"concurrent DELETE race had unexpected outcomes: {delete_outcomes}")
    assert_no_overlap(delete_staff, target)
    checks.append("concurrent_delete_release_race_safe")

    return {"checks": checks, "correctness": "PASS"}


def _with_connection(dsn: str, operation) -> None:
    with psycopg.connect(dsn) as conn:
        operation(conn)


def _interrupted_index_recovery_test(dsn: str, schema: str) -> dict[str, object]:
    # Terminate a real CREATE INDEX CONCURRENTLY backend, verify the invalid
    # catalog entry, remove it concurrently, and retry with the same name.
    name = "ix_overlap_guard_retry"
    table = sql.Identifier(schema, "recovery_slots")
    statement = sql.SQL(
        "CREATE INDEX CONCURRENTLY {} ON {} (tenant_id, business_id, staff_id, starts_at)"
    ).format(sql.Identifier(name), table)

    build_error: list[str] = []

    def build() -> None:
        try:
            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute(statement)
        except Exception as exc:
            build_error.append(type(exc).__name__)

    thread = threading.Thread(target=build, daemon=True)
    thread.start()
    backend_pid = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and thread.is_alive():
        with psycopg.connect(dsn) as monitor:
            row = monitor.execute("""
                SELECT p.pid
                FROM pg_stat_progress_create_index AS p
                JOIN pg_class AS idx ON idx.oid = p.index_relid
                JOIN pg_namespace AS ns ON ns.oid = idx.relnamespace
                WHERE ns.nspname = %s AND idx.relname = %s
                LIMIT 1
            """, (schema, name)).fetchone()
        if row:
            backend_pid = row[0]
            break
        time.sleep(0.005)

    if backend_pid is None:
        thread.join(timeout=30)
        raise AssertionError(
            "could not observe CREATE INDEX CONCURRENTLY in pg_stat_progress_create_index; "
            "interruption recovery was not exercised"
        )

    with psycopg.connect(dsn) as monitor:
        terminated = monitor.execute(
            "SELECT pg_terminate_backend(%s)", (backend_pid,)
        ).fetchone()[0]
    if not terminated:
        raise AssertionError("PostgreSQL did not terminate the concurrent index-build backend")
    thread.join(timeout=30)
    if thread.is_alive():
        raise TimeoutError("terminated index-build client did not exit")

    with psycopg.connect(dsn) as conn:
        invalid = conn.execute("""
            SELECT i.indisvalid
            FROM pg_index AS i
            JOIN pg_class AS idx ON idx.oid = i.indexrelid
            JOIN pg_namespace AS ns ON ns.oid = idx.relnamespace
            WHERE ns.nspname = %s AND idx.relname = %s
        """, (schema, name)).fetchone()
    if invalid is None or invalid[0]:
        raise AssertionError(
            f"interrupted build did not leave an invalid index as expected; client={build_error}"
        )

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP INDEX CONCURRENTLY {}.{}").format(
            sql.Identifier(schema), sql.Identifier(name)
        ))
        conn.execute(statement)

    with psycopg.connect(dsn) as conn:
        valid = conn.execute("""
            SELECT i.indisvalid
            FROM pg_index AS i
            JOIN pg_class AS idx ON idx.oid = i.indexrelid
            JOIN pg_namespace AS ns ON ns.oid = idx.relnamespace
            WHERE ns.nspname = %s AND idx.relname = %s
        """, (schema, name)).fetchone()
    if valid is None or not valid[0]:
        raise AssertionError("concurrent index retry did not produce a valid index")
    return {
        "backend_termination": "PASS",
        "invalid_index_cleanup": "PASS",
        "retry": "PASS",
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
        _create_table(conn, schema, "recovery_slots")
        _seed(conn, schema, "recovery_slots", max(rows, 250_000))

    try:
        baseline = _baseline_lock_test(dsn, schema)
        concurrent_index = _concurrent_index_writer_test(dsn, schema)
        query_plan = _query_plan_test(dsn, schema)
        recovery = _interrupted_index_recovery_test(dsn, schema)
        with psycopg.connect(dsn) as conn:
            _install_candidate_trigger(conn, schema)
        correctness = _correctness_test(dsn, schema)
        race_test = _concurrent_booking_race_test(dsn, schema)
        mutation_races = _concurrent_mutation_race_test(dsn, schema)
        return {
            "synthetic_rows_per_table": rows,
            "baseline": baseline,
            "concurrent_gist_index": concurrent_index,
            "query_plan": query_plan,
            "trigger_correctness": correctness,
            "concurrent_booking_races": race_test,
            "concurrent_mutation_races": mutation_races,
            "interrupted_index_recovery": recovery,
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
