# Booking overlap online-migration rehearsal

## Purpose

Revision 0037 adds an exclusion constraint directly to the populated `appointment_slots` table. PostgreSQL builds the constraint's GiST index as part of the constraint DDL, while holding a strong table lock. This rehearsal compares that baseline with an experimental online candidate:

- Build a GiST lookup index using `CREATE INDEX CONCURRENTLY`.
- Enforce the overlap invariant with a database trigger that serializes occupied-slot writes for the same tenant/business/staff key using transaction-scoped advisory locks.
- Reject non-`READ COMMITTED` transactions until stronger isolation semantics are proven.

The candidate remains a research prototype. It does not change migration 0037 or the migration chain.

## Smoke and larger rehearsal

The pull-request workflow runs 10,000 synthetic rows per table on a disposable PostgreSQL 18 service. Manual dispatch defaults to 500,000 rows per table:

- Workflow: `.github/workflows/booking-overlap-online-rehearsal.yml`
- Manual input: `rows`
- Database: disposable PostgreSQL 18 GitHub Actions service
- Data: deterministic synthetic appointment slots only
- Cleanup: isolated schema dropped in a `finally` block

No production or staging database, credentials, customer data, or Railway/Render resource is used.

## Assertions and measurements

The harness now fails the job if any concurrent writer fails, if all eight concurrent writes do not complete, or if no write completes during the concurrent index-build interval. It reports index-build duration and writer p95 latency.

The trigger correctness checks cover:
- Overlapping INSERT rejection.
- UPDATE into an occupied overlap rejection.
- Occupied status transition and release back to available.
- Staff reassignment into an occupied overlap rejection.
- DELETE releasing a slot for a subsequent booking.
- Fail-closed rejection of `REPEATABLE READ`.
- Five repeated two-contender INSERT races, each requiring exactly one accepted booking and one overlap rejection.\n- Concurrent UPDATE, staff reassignment, business reassignment, and available-to-booked status-transition races, each requiring exactly one accepted mutation, one overlap rejection, and a final no-overlap assertion.\n- A concurrent DELETE-versus-replacement-INSERT race; either a conservative overlap rejection or a successful replacement is accepted, but the final state must never contain overlapping occupied slots.\n- An `EXPLAIN (FORMAT JSON)` assertion for the trigger-equivalent tenant/business/staff/range predicate. The assertion requires the planner to select `ix_overlap_guard_lookup` under normal planner settings; it does not force index scans or assert unstable cost estimates.

The index-recovery check deliberately causes a concurrent unique-index build to fail on duplicate synthetic tenant values, verifies PostgreSQL marks the resulting index invalid, drops it with `DROP INDEX CONCURRENTLY`, and retries the candidate GiST index using the same name.

**Recovery-test limitation:** this is failed-build/invalid-index cleanup and retry injection. It is not yet a process-kill test of an actually interrupted concurrent index build. A separate backend-termination test remains required before claiming interruption recovery is proven.

## Remaining acceptance criteria

A successful synthetic run is not production readiness. Before changing revision 0037:

1. Obtain aggregate-only production counts for `appointment_slots` and relevant active slots; do not export row-level/customer data.
2. Size synthetic rows and distribution above observed production volume with headroom; model tenant/business/staff cardinality, active/inactive rows, slot density and buffers.
3. Extend concurrent mutation coverage further: current races cover UPDATE, staff reassignment, business reassignment, status transition, and DELETE-versus-replacement INSERT. Combined multi-column mutation races remain additional coverage.
4. Verify trigger snapshot behavior and advisory-lock semantics on the exact production PostgreSQL major version.
5. Confirm the partial GiST index is selected by an `EXPLAIN (FORMAT JSON)` predicate equivalent to the trigger conflict lookup; validate the plan on the production PostgreSQL major version and representative production cardinality.
6. Measure index-build impact, WAL, CPU/I/O, lock waits, and write/application booking p50/p95/p99 under representative concurrency.
7. Review the true interrupted-build test and confirm its backend termination, invalid-index cleanup, and retry behavior are reliable across the exact production PostgreSQL major version.
8. Test pre-existing overlaps and races at trigger installation; ensure failure cannot leave undocumented partial state or advance Alembic incorrectly.
9. Confirm application isolation settings and that no code disables triggers or changes `session_replication_role`.
10. Review a staged rollout/backfill strategy and compatibility across every migration from 0030 through 0046.

## Current decision

**NO-GO to edit or run production migration 0037 based only on this prototype.** The new synthetic concurrent mutation and query-plan gates must pass in CI and the larger rehearsal, then be checked against sanitized production metadata. Passing those gates still does not establish production readiness; compatibility, isolation/snapshot behavior, recovery, representative load, WAL/lock impact, and all migrations 0030–0046 remain acceptance criteria. No production or staging operation is authorized by this document.
