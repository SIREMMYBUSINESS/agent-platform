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
- resulting Alembic revision.

The output is aggregate-only and contains no customer data, row identifiers,
payloads, credentials, or connection strings.

## Correctness and compatibility assertions

- 0030 creates one region assignment per tenant.
- 0042 selects a default only for the single-business tenant; multi-business
  and zero-business tenants remain unset.
- 0043 classifies all pre-existing `sending` rows as `outcome_unknown` and
  creates exactly one delivery-attempt record per legacy row.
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

The fixture's 25 post-0043 writes test the 0044 lease update boundary; they do
not prove that concurrent writes during 0043's SELECT/loop/UPDATE sequence are
race-free. That race requires a separate producer-concurrency test and remains
an acceptance gate.

A passing run does not approve editing 0037, changing the production executor,
or running any production migration. The existing production migration
workflow remains stop-dependent and must not be used for an online execution.
