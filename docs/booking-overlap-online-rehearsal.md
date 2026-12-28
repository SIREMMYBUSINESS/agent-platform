# Booking overlap online-migration rehearsal

## Purpose

Revision 0037 currently adds a PostgreSQL exclusion constraint directly to the populated `appointment_slots` table. PostgreSQL must build the constraint's GiST index as part of `ALTER TABLE ... ADD CONSTRAINT ... EXCLUDE`; this requires a strong table lock while the index is built and can block booking writes.

This harness compares that baseline lock behavior with an **experimental** online candidate:
- Build a GiST lookup index using `CREATE INDEX CONCURRENTLY`.
- Enforce the overlap invariant with a database trigger that serializes writes for the same tenant/business/staff key using transaction-scoped advisory locks, then checks the occupied range.
- Reject non-READ-COMMITTED transactions rather than silently claiming concurrency correctness under an isolation mode not validated by this prototype.

The candidate is a research prototype, not an approved replacement for migration 0037. It does not modify the migration chain or application schema.

## Run

The PR workflow runs a 10,000-row smoke rehearsal on PostgreSQL 18. A manually dispatched run defaults to 500,000 synthetic rows per table and accepts a larger row count:

- Workflow: `.github/workflows/booking-overlap-online-rehearsal.yml`
- Manual dispatch input: `rows`
- Database: disposable PostgreSQL 18 GitHub Actions service container
- Data: deterministic synthetic appointment slots only
- Cleanup: drops the isolated temporary schema in a `finally` block

No production or staging connection string, credential, data export, or Railway/Render resource is used.

## Measurements

The script reports:
- Time spent building the baseline exclusion constraint.
- Time a concurrent writer waited while the baseline table lock was held.
- Duration of the concurrent GiST index build.
- Number of writes completed during that concurrent build and their p95 latency.
- Result of two simultaneous attempts to book the same occupied interval.

The concurrency correctness assertion requires exactly one competing booking to succeed and the other to be rejected.

## Important limitations / acceptance criteria

A successful synthetic run is not proof of production readiness. Before changing revision 0037:
1. Obtain aggregate-only production counts for `appointment_slots` and relevant active slots, without exporting row-level/customer data.
2. Set the rehearsal row count and distribution to exceed the observed production volume with headroom; model the actual number of tenants, businesses, staff, active/inactive rows, slot density, and buffer distribution.
3. Verify trigger behavior for INSERT, UPDATE (including staff/business reassignment and status transitions), and DELETE under concurrent transactions. Add tests for READ COMMITTED and fail-closed behavior for stronger isolation levels.
4. Verify PostgreSQL snapshot semantics and advisory-lock behavior on the exact production PostgreSQL major version.
5. Measure query plans to confirm the partial GiST index is used by the trigger conflict lookup.
6. Measure index-build impact, WAL volume, CPU/I/O, lock waits, write p50/p95/p99 and application booking latency under representative concurrent workload.
7. Test interrupted concurrent index creation, retry, invalid-index cleanup, and idempotent migration recovery.
8. Test pre-existing overlaps and races at trigger installation. A failed migration must not leave an undocumented partially installed trigger/index or advance Alembic incorrectly.
9. Confirm the application writes with READ COMMITTED isolation and that no code path disables triggers or changes `session_replication_role`.
10. Review a staged rollout/backfill strategy. The current prototype only guards new writes after trigger installation; it does not migrate production rows or replace the existing exclusion constraint.

## Current decision

**NO-GO to edit or run production migration 0037 based only on this prototype.** The rehearsal is intended to falsify the candidate quickly and collect measurements. The candidate must pass correctness, concurrency, recovery, and production-sized load criteria before it can replace the existing exclusion constraint. No production or staging operation is authorized by this document.
