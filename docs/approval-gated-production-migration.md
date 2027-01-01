# Production migration executor — retired safety boundary

**Status: DISABLED. Do not dispatch or invoke the legacy production migration path.**

The previous workflow and helper scripts are retired because they do not match the current production topology or the merged execution runbook:

- The old stop controller targeted a combined API/worker deployment, while production has separate API and worker services.
- Its worker identity wiring was incorrect and pointed at the API service ID.
- The old executor invoked Alembic once from `0029_single_worker_heartbeat` directly to `0046_redundant_index_cleanup`, without the 17 independent revision checkpoints required by the runbook.
- The old workflow allowed operator waivers for upstream/provider drain and backup/restore evidence. Those waivers are not acceptable substitutes for hard safety gates.

The legacy components are now inert retirement stubs:

- `.railway/production-quiescence.mjs` rejects the combined-service stop request before any Railway API call.
- `.railway/production-migration-sandbox.mjs` exits before importing the Railway SDK or creating a Sandbox.
- `scripts/production_migration_executor.py` exits before importing a database driver or Alembic.
- `.github/workflows/railway-production-db-migration.yml` has its production job explicitly disabled.

CI tests prove these paths fail closed without Railway requests, Sandbox creation, database connections, or Alembic execution.

## Requirements for a replacement

A replacement is a separate engineering change and must provide all of the following before it can be enabled:

1. Independently resolve and verify the production API and worker service IDs, deployment IDs, SHAs, regions, replica counts and states.
2. Use distinct, reviewed service controls. Never use API deployment removal as a proxy for worker quiescence.
3. Establish an observable write barrier covering API writers, worker consumers, schedulers, webhooks, external producers, provider calls and callbacks, and relevant database transactions.
4. Require a fresh backup and a successful restore rehearsal from that exact backup. No operator waiver.
5. Require production-sized rehearsal evidence for migrations 0037, 0042, 0043, 0044 and 0046, including lock/WAL/storage budgets and interrupted non-transactional DDL reconciliation.
6. Execute exactly one literal next Alembic revision per invocation. Independently verify the Alembic version row and revision-specific invariants on a new read-only connection, then require an explicit checkpoint before the next revision.
7. Reject `head`, arbitrary revision strings, multi-revision ranges, implicit retries, stamps, downgrades and automatic recovery.
8. Keep production execution behind a protected environment and explicit, action-specific authorization. CI and rehearsals must use disposable PostgreSQL only.

The authoritative operational sequence is in [the 0029 → 0046 execution runbook](production-migration-execution-runbook-0029-0046.md).

**Merging the retirement change does not migrate, deploy, stop, restart, restore, or otherwise mutate production. The production migration remains NO-GO until the replacement has passed CI and all operational evidence gates.**
