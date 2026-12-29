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
- concurrent synthetic producer inserts during 0043, with configurable write count;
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

The concurrent producer stress test exercises inserts during 0043's
backfill transaction. It is intentionally designed to fail if a producer row
is classified as `outcome_unknown` without an attempt ledger entry, or if a
row that remains `sending` does not receive a 0044 lease. This is a bounded
synthetic concurrency test, not a proof under arbitrary production traffic,
multiple producer processes, provider calls, or all transaction timing
interleavings. The 25 post-0043 writes continue to exercise the 0044 lease
update boundary.

The optimized 0043 candidate uses one set-based `INSERT ... SELECT` for the
legacy attempt ledger, one set-based status update, and creates the two
secondary indexes after the backfill. This avoids loading the full legacy
cohort into Python and avoids maintaining those secondary indexes row by row.
The migration still performs the schema change and backfill in its Alembic
transaction; this change is intended to reduce transaction duration and WAL,
not to claim that 0043 is lock-free or safe for unrestricted online traffic.

A passing run does not approve editing 0037, changing the production executor,
or running any production migration. The existing production migration
workflow remains stop-dependent and must not be used for an online execution.


## CI scale matrix

Pull-request CI runs the full disposable chain at:
- 10,000 legacy rows with 250 concurrent producer inserts;
- 100,000 legacy rows with 500 concurrent producer inserts;
- 500,000 legacy rows with 1,000 concurrent producer inserts.

Manual dispatch can select one legacy row count and producer-write count.
The producer writes are paced throughout 0043 and all runs use the ephemeral
GitHub Actions PostgreSQL service only.
