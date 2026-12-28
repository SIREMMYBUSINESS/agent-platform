# Production online-migration readiness audit: 0029 -> 0046

## Scope and safety boundary

This is a static source review of the linear Alembic chain from the production starting revision `0029_single_worker_heartbeat` through `0046_redundant_index_cleanup`, plus a review of the existing production migration executor and preflight contract.

**This document does not authorize or execute a production migration.** No production database, Railway service, deployment, environment variable, or credential is accessed or changed by this audit. The current stop-dependent production workflow is not an online-migration mechanism and must not be used for an online run.

Target remains exactly `0046_redundant_index_cleanup`; do not substitute `head`.

## Executive result

**NOT READY for an online production migration.** The chain contains operations whose lock duration, scan cost, transaction duration, and application compatibility have not been demonstrated safe under concurrent traffic. In particular, revision 0037 creates an exclusion constraint with a non-concurrent GiST index build on the existing `appointment_slots` table. This is a material write-blocking risk and must be redesigned or separately proven acceptable before online execution.

The current production deployment is reported at release `640fcc0af4b65ceed25b53b82e8427411dca4990`, with the database at `0029_single_worker_heartbeat`. This review does not prove that the deployed binary is compatible with every intermediate schema state.

## Revision-by-revision static inventory

| Revision | Operation observed in upgrade | Online-readiness assessment |
|---|---|---|
| 0030 `tenant_database_assignments` | Creates table/index, then `INSERT ... SELECT` from all tenants. | New-object DDL is additive; the tenant-wide insert runs in the migration transaction and needs duration/row-count assessment. |
| 0031 `voice_number_routes` | Creates table and index. | Additive; verify lock acquisition and index build duration, plus deployed code compatibility. |
| 0032 `workspace_identity_magic_links` | Creates five tables, unique constraints and indexes. | Additive but introduces passwordless-session schema. Schema creation does not authorize or enable passwordless login; retain API-key-only auth policy. Assess DDL lock acquisition and ensure runtime routes remain disabled/unreachable as intended. |
| 0033 `business_voice_rate_limits` | Adds non-null column with constant default and a check constraint to `businesses`. | PostgreSQL version affects default-column cost; constraint validation and table-lock acquisition need measurement. Do not assume batch mode makes PostgreSQL DDL online. |
| 0034 `workspace_staff_mappings` | Creates mapping and audit tables, foreign keys, unique constraints and indexes. | Additive, but FK/unique index creation has lock and validation costs. Confirm referenced composite keys exist and runtime compatibility. |
| 0035 `message_sent_by_staff` | Adds nullable column, FK and check constraint to `messages` through batch alter. | FK validation can scan existing rows; lock levels and actual PostgreSQL SQL emitted by batch mode need measurement. |
| 0036 `nullable_event_log_conversation` | Alters `event_logs.conversation_id` from NOT NULL to nullable. | Requires table DDL lock; quantify lock acquisition and ensure all deployed readers/writers tolerate NULL. |
| 0037 `booking_slot_overlap_protection` | Installs `btree_gist`; adds columns/checks; scans for overlap; adds an exclusion constraint using `EXCLUDE USING gist` on existing `appointment_slots`. | **BLOCKER.** The exclusion constraint builds its GiST index as part of `ALTER TABLE`; this is not `CREATE INDEX CONCURRENTLY`. It can hold strong locks and block writes while scanning/building. Existing overlap check is a separate preflight and is subject to races until the constraint is installed. Requires an online-safe redesign (e.g. staged concurrent index/constraint strategy where PostgreSQL permits it) or an explicitly accepted maintenance window. |
| 0038 `staff_availability_and_holidays` | Adds non-null defaulted staff column/check; creates schedule, time-off and holiday tables with indexes and constraints. | Mostly additive; assess DDL locks and constraint/index builds. Confirm application handles the new staff default and tables. |
| 0039 `voice_transcription_consent_and_call_capture` | Creates consent and call-capture tables with foreign keys, unique constraints and indexes. | Additive; validate referenced keys and runtime feature gating. |
| 0040 `voice_call_booking_turns` | Creates voice-call-turn table with multiple foreign keys, unique constraint and index. | Additive; assess FK/unique build cost and ensure call handling remains compatible during rollout. |
| 0041 `tenant_directory_audit` | Creates audit table/index, function and append-only trigger. | Additive; review trigger/function privilege requirements and ensure any writers are compatible. |
| 0042 `tenant_default_business` | Adds nullable column and FK; scans tenants/businesses and updates each unambiguous single-business tenant in Python loop. | **High risk until measured.** Full aggregation scan plus potentially many row updates inside one migration transaction; creates row locks/WAL and may be long-running. Needs a separately resumable/batched backfill and validation plan or measured evidence that the production data set is trivially small. |
| 0043 `outreach_provider_outcomes` | Adds provider-call marker; drops/recreates outreach status check; creates attempt table/index; copies legacy `sending` rows and changes their status to `outcome_unknown`. | **High risk.** Existing-table constraint DDL and data migration run together. Worker behavior and live writes to `outreach_messages` must be reconciled; a concurrent writer could race the legacy `sending` classification unless producers/worker are coordinated. The deployed worker currently reports `outreach_lease_recovery` persistence failures; this must be resolved and schema/runtime compatibility proven first. |
| 0044 `outreach_delivery_leases` | Adds nullable lease column, creates regular index, updates every `sending` row. | **High risk.** Regular index build is not concurrent; update may lock and rewrite matching rows and generate WAL. Must assess table size, live worker races and index build lock behavior. |
| 0045 `public_demo_chat` | Creates three tables and indexes. | Additive; preserve production feature-disabled policy and verify no production route enables the demo. |
| 0046 `redundant_index_cleanup` | Drops two redundant indexes with `DROP INDEX CONCURRENTLY` inside Alembic `autocommit_block()`. | Concurrent drops reduce table blocking but can wait for old transactions/snapshots. Each autocommit boundary means failure can leave one index dropped and the other present while Alembic revision remains at 0045. Retry/reconciliation behavior must be tested. |

## Cross-cutting compatibility and execution findings

1. **Intermediate schema compatibility is unproven.** The production executor checks exact starting revision and performs a read-only preflight, then upgrades directly to 0046. It does not demonstrate that the currently deployed release can safely serve traffic after each intermediate revision or during a partially completed revision.
2. **The worker failure is a release blocker.** The known `outreach_lease_recovery` persistence failure is directly related to fields introduced by 0043/0044. A migration must not be treated as a repair by itself: the deployed worker code, migration code, startup behavior, and recovery query must be checked together.
3. **The existing executor is not an online-readiness proof.** Its source says it does not pause/resume the application; however, the currently protected workflow also contains a stop-dependent quiescence stage and requires `OUTREACH_QUIESCENCE_VERIFIED`. Do not remove those gates or invoke this workflow as an online migration.
4. **Read-only preflight is point-in-time.** The current preflight checks revision 0029, schema drift, appointment overlaps, tenant/business cardinality, event-log rows, outreach status counts, extension/privilege and duplicate/unique index state. It does not by itself prove the state remains safe while concurrent application writes continue.
5. **A single long Alembic transaction is not a backfill strategy.** Revisions 0030, 0042, 0043 and 0044 contain data operations; lock duration, transaction age, WAL growth, replication lag, statement timeouts and rollback cost must be measured.
6. **Rollback is not equivalent to restoring availability.** Downgrades 0036, 0042, 0043 and 0044 can delete, rewrite, or reclassify data. In particular 0043/0044 deliberately fail closed for outreach outcomes. A rollback plan must describe data semantics, not only whether downgrade functions exist.
7. **No active human users is not proof of no background writers.** API requests, webhooks, queue consumers, cron/scheduled jobs and external provider callbacks may still write.

## Required evidence before an online execution design can be approved

- Run the complete 0029-to-0046 chain against a production-sized, isolated PostgreSQL clone with representative row counts and concurrent read/write workload. Capture per-revision duration, lock waits, blocked sessions, WAL volume, table/index growth, replication lag and query plans. Do not use production for this rehearsal.
- Specifically redesign or prove an acceptable lock budget for 0037. A plain exclusion constraint creation on the live table is not accepted as online-safe by this audit.
- Convert large data backfills (especially 0042, 0043 and 0044) into explicit, bounded, observable, resumable steps where necessary, with idempotency and race handling. Preserve exact business semantics and fail-closed outreach behavior.
- Validate the exact deployed release commit against the pre-migration schema, every intermediate compatibility boundary that can be exposed, and the final schema. If an expand/contract sequence requires an application release first, create a separate reviewed release plan.
- Resolve the `outreach_lease_recovery` failure; test the worker against the intended schema and verify its startup and recovery behavior.
- Add lock/statement timeouts and explicit lock-wait abort behavior appropriate to the measured budget. A timeout must fail closed without automatically retrying a partially completed migration.
- Define recovery for each non-transactional or partially committed operation, especially revision 0046's concurrent index drops. Verify index validity/readiness and Alembic revision reconciliation after simulated interruption.
- Re-run the read-only production preflight immediately before any separately authorized execution; compare its exact revision/schema assumptions to the reviewed plan.
- Build a distinct online execution workflow. It must not call `deploymentRemove`, scale/stop/redeploy Railway services, or require a false upstream-drain attestation. It must retain exact DB identity, exact start and target revisions, release SHA, protected production approval, explicit migration authorization, advisory locking, bounded execution and post-migration verification.
- Keep public demo chat disabled in production and workspace login API-key-only unless separately authorized.

## Current decision

**NO-GO for online production migration.** This is a source-level readiness audit, not a migration rehearsal. The most important blocker is 0037's non-concurrent exclusion-constraint build; additional blockers are unmeasured backfills/constraint validation, unproven deployed-app compatibility, and the unresolved outreach worker recovery error.

No production action is authorized by this document. A future execution proposal must be reviewed separately and explicitly authorized.


## Audited migration source files

- `0030_tenant_database_assignments.py`
- `0031_voice_number_routes.py`
- `0032_workspace_identity_magic_links.py`
- `0033_business_voice_rate_limits.py`
- `0034_workspace_staff_mappings.py`
- `0035_message_sent_by_staff.py`
- `0036_nullable_event_log_conversation.py`
- `0037_booking_slot_overlap_protection.py`
- `0038_staff_availability_and_holidays.py`
- `0039_voice_transcription_consent_and_call_capture.py`
- `0040_voice_call_booking_turns.py`
- `0041_tenant_directory_audit.py`
- `0042_tenant_default_business.py`
- `0043_outreach_provider_outcomes.py`
- `0044_outreach_delivery_leases.py`
- `0045_public_demo_chat.py`
- `0046_redundant_index_cleanup.py`
