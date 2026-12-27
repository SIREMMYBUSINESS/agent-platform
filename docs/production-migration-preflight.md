# Production migration preflight: 0029 to 0046

This runbook separates source-graph validation, read-only production inspection,
recovery readiness, and any eventual migration. Passing one gate never
authorizes the next.

## 1. Exact migration target

The reviewed chain starts at `0029_single_worker_heartbeat` and ends at
`0046_redundant_index_cleanup`. The source-graph workflows require exactly one
Alembic head, `0046_redundant_index_cleanup`, and inspect the complete history
from the recorded production starting revision.

The operator must supply the exact 40-character release commit currently
deployed to Railway. There is intentionally no stale default SHA in the
manual workflows.

## 2. Read-only production checker

`scripts/production_migration_preflight.py` runs only in the short-lived,
private Railway Sandbox. It begins a transaction with `SET TRANSACTION READ
ONLY` and emits `READ_ONLY_PREFLIGHT=PASS` only if all blocking checks pass.

It verifies:

- Database identity is exactly `railway / postgres / public`.
- The only Alembic revision is exactly `0029_single_worker_heartbeat`.
- All baseline tables needed for checks exist.
- Tables and columns introduced by migrations 0030–0045 are absent at the
  expected starting revision; unexpected objects indicate partial/manual drift.
- Every tenant has a non-null `default_region_id` for migration 0030.
- Tenant/business cardinality is reported for migration 0042. Zero-business
  and multi-business tenants are valid outcomes and remain unset by that
  migration; the checker reports them rather than selecting a default.
- Reserved/booked appointment overlaps and unsupported slot statuses are
  zero before migration 0037.
- `event_logs.conversation_id` retains its pre-0036 NOT NULL contract, and
  composer audit rows that would be removed by a downgrade are counted.
- Outreach statuses match the pre-0043 schema, and no rows remain in `sending`.
  Any `sending` rows are a stop condition for operator review; the migration
  must not cause an automatic resend.
- `btree_gist` is installed or the database role has CREATE privilege to
  install it during migration 0037.
- Both ordinary indexes targeted by migration 0046 exist and are valid.
- Their backing unique constraints and indexes remain present, validated,
  valid, and ready.

The checker reports row counts and schema facts only. It does not normalize
statuses, update tenants, install extensions, create indexes, run Alembic, or
change any database object.

## 3. Outreach compatibility and at-most-once safety

Migration 0043 adds `provider_call_started_at` and
`outreach_delivery_attempts`, then conservatively moves legacy `sending` rows
to `outcome_unknown`. Migration 0044 adds
`delivery_lease_expires_at` and its index.

At revision 0029, those columns and the attempt table are expected to be absent.
If any are already present, the checker treats that as schema drift and stops.
The preflight also requires zero `sending` rows before the migration window.
The separate protected outreach-quiescence check remains required; a clean
database count is not proof that the worker or upstream producers are paused.

The migration sandbox explicitly transfers the reviewed checker and executor
from the workflow-tooling checkout. It does not silently import a stale checker
from the deployed application release.

## 4. Compatibility constraints

- Migration 0032 creates workspace identity and magic-link schema objects.
  This does not enable passwordless login. Workspace authentication remains
  API-key-only unless separately authorized and implemented.
- Migration 0045 creates public-demo persistence tables. The feature remains
  staging-only and disabled by default in production.
- Migration 0046 removes only the two redundant ordinary indexes. Its unique
  constraints and backing indexes must remain intact.
- The executor targets the exact revision `0046_redundant_index_cleanup`;
  it never uses Alembic `head`.

## 5. CI and authorization boundaries

The PR CI validates the read-only report gates, query construction, Python
tests, migration graph, and guarded migration-runner syntax. It does not
connect to production.

The Railway database preflight remains manual-only. Its
`authorize_production_preflight` input defaults to `false`, and the job also
requires approval by the protected GitHub `production` environment before it
accesses the Railway token. Do not dispatch it as part of PR validation.

The migration workflow remains hard-disabled pending independently proven
worker quiescence, producer pause, and a verified restore. Merging this PR,
passing CI, or receiving `READ_ONLY_PREFLIGHT=PASS` does not authorize a
production migration.

## 6. Recovery gate

Before any migration is separately considered, require a fresh recoverable
backup or export, an isolated restore rehearsal, and recorded evidence that
the restored data and schema are usable. The historical December 13 backup is
not a fresh pre-migration recovery point. PITR and scheduled backups were
previously unavailable; do not assume either is enabled.

No downgrade, automatic retry, database restore, application restart, or
production migration is performed by this preflight.
