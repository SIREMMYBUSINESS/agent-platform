# Full migration-chain rehearsal: 0029 to 0046

## Purpose and safety

This rehearsal exercises the exact production migration path from
`0029_single_worker_heartbeat` through `0046_redundant_index_cleanup`.
It starts from a fresh disposable PostgreSQL 18 database, builds the schema
through Alembic 0029, seeds deterministic synthetic rows, then applies each
revision individually.

The script rejects non-local database hosts. The workflow uses only its
ephemeral GitHub Actions PostgreSQL service. It has no Railway/Render
credentials, no production/staging connection, and no service-control
permissions. It does not alter migration 0037 or execute against production.

## Synthetic data

The fixture models:
- one tenant with one business;
- one tenant with two businesses;
- one tenant with no businesses;
- a configurable synthetic cohort of legacy `sending` outreach messages;
- 25 synthetic producer transactions committed before 0043's backfill snapshot;
- concurrent synthetic producer inserts started only after the metadata commit
  and while the backfill statement is active (configurable write count);
- 25 additional synthetic `sending` messages inserted after 0043 and before
  0044 to exercise the lease backfill's intended between-revision window;
- an empty appointment_slots table, matching the aggregate production
  diagnostic (zero rows).

The larger booking-overlap load/correctness rehearsal remains separate. Its
500,000-row synthetic measurements do not replace this complete migration-chain
exercise.

## Measurements

For each of the 17 revisions, the script reports:
- wall-clock duration;
- WAL byte delta;
- relation-size deltas for migration-relevant tables;
- sampled peak lock waiters and total lock-wait samples;
- successful/error counts for concurrent read probes;
- resulting Alembic revision;
- concurrent producer insert completion, errors, and p50/p95/max write latency during 0043.

The output is aggregate-only and contains no customer data, row identifiers,
payloads, credentials, or connection strings.

## Correctness and compatibility assertions

- 0030 creates one region assignment per tenant.
- 0042 selects a default only for the single-business tenant; multi-business
  and zero-business tenants remain unset.
- 0043 classifies all pre-existing `sending` rows as `outcome_unknown` and
  creates exactly one delivery-attempt record per legacy row;
- pre-snapshot producer rows are classified by 0043 with one attempt row;
- every concurrent producer row is accounted for: either `outcome_unknown`
  with exactly one attempt row, or still `sending` with no attempt row and a
  non-null 0044 delivery lease; missing rows, inconsistent ledger states, and
  missing leases fail the run.
- 0044 assigns leases to synthetic `sending` rows introduced after 0043.
- 0037 installs the expected exclusion constraint.
- 0046 removes the two redundant indexes while preserving the corresponding
  unique indexes/constraints.
- Final SQLModel ORM reads for Tenant, Business, and OutreachMessage succeed.

## Limitations

This is a synthetic rehearsal, not a sanitized production clone. The production
appointment_slots table was empty, so this run intentionally does not claim a
production-sized 0037 index-build benchmark. The separate booking rehearsal
covers 500,000 synthetic rows and its own concurrency assertions.

Read probes are not a substitute for the real API/worker traffic mix. The
reported lock samples are observational and can miss very short waits. WAL
deltas are database-wide PostgreSQL statistics and must be interpreted with
the measured fixture and isolated database in mind.

The producer stress test exercises three commit windows: producer rows
committed before the 0043 snapshot, inserts started while the backfill
statement is active (therefore after that statement's snapshot), and 25 rows
inserted after 0043 but before 0044. The first cohort must be classified by
0043 with an attempt row; the concurrent cohort must be accounted for and any
row left `sending` must receive a 0044 lease; the final cohort must also
receive a lease. This is a bounded synthetic concurrency test, not a proof
under arbitrary production traffic, multiple producer processes, provider
calls, or all transaction timing interleavings.

The 0043 follow-up experiment separates its phases:
- metadata DDL adds the expanded status check as `NOT VALID`, then commits;
- the check is validated in a separate phase using PostgreSQL's weaker
  `SHARE UPDATE EXCLUSIVE` lock, which permits ordinary DML;
- the attempt-ledger `INSERT ... SELECT` and status `UPDATE` run together in
  an explicit `REPEATABLE READ` transaction so both statements share one
  snapshot;
- the two secondary indexes are created with `CREATE INDEX CONCURRENTLY`
  after the backfill transaction.

The metadata operations are idempotent. If the process fails after metadata
commit but before the backfill commits, the Alembic revision remains 0042;
the attempt-ledger insert and status update roll back together, and retry can
reuse the already-created metadata. The unique (message_id, attempt_number)
key plus `ON CONFLICT DO NOTHING` also protects retry if a backfill attempt
was already committed. Concurrent index creation uses `IF NOT EXISTS` so a
completed indexes are retained on retry, while invalid indexes left by an
interrupted concurrent build are dropped concurrently and rebuilt on retry.

The rehearsal deliberately injects an update-trigger failure after metadata
commit. It verifies that the Alembic version remains 0042, the metadata remains
present, the attempt insert rolls back, and a clean retry completes. Before
0043 it also interrupts a real synthetic CREATE INDEX CONCURRENTLY build while
an older snapshot is held open, verifies PostgreSQL leaves an invalid index,
and confirms 0043 drops and rebuilds that index before completion. It also
starts producer inserts only after it observes the committed metadata phase
and an active backfill statement. The monitor asserts that the migration
backend holds no `ACCESS EXCLUSIVE` lock on `outreach_messages` during
constraint validation or the backfill phases.

For each observed 0043 phase (metadata, attempt insert, status update, and
both concurrent index builds), the harness reports a phase window, lock
samples, and the database-wide WAL delta observed during that window. These
WAL values are phase-attributed global deltas, not per-backend WAL: when
producer writes overlap a phase, their WAL is included. The whole-revision WAL
delta is also retained. A separate no-producer control run is still required
before attributing all observed WAL to the migration itself.

This experiment tests one controlled insert workload and a bounded failure
point. It does not prove correctness for arbitrary producer updates, worker
state transitions, multiple migration processes, provider calls, or all
possible crash points. It is not a claim that 0043 is lock-free or approved
for unrestricted production traffic.

A passing run does not approve editing 0037, changing the production executor,
or running any production migration. The existing production migration
workflow remains stop-dependent and must not be used for an online execution.


## CI scale matrix

Pull-request CI runs paired producer and no-producer control rehearsals:
- 10,000 legacy rows with 250 concurrent producer inserts, plus a 0-insert control;
- 100,000 legacy rows with 500 concurrent producer inserts, plus a 0-insert control;
- 500,000 legacy rows with 1,000 concurrent producer inserts, plus a 0-insert control.

The no-producer control gives phase-window WAL deltas without concurrent
producer transactions. The paired run helps distinguish migration WAL from
producer WAL, while remaining an aggregate database-wide measurement.

Manual dispatch can select one legacy row count and producer-write count.
The producer writes are paced throughout 0043 and all runs use the ephemeral
GitHub Actions PostgreSQL service only.
