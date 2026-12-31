# Production database upgrade plan: 0029 → 0046

## Status and decision boundary

**Design and preflight plan only. This document does not authorize or execute a production migration, deployment, worker restart, queue mutation, provider request, restore, or service stop.**

The requested outcome is to bring Railway production from the reported Alembic revision `0029_single_worker_heartbeat` to the repository's exact latest revision `0046_redundant_index_cleanup`. The live starting revision, schema, topology, and release SHAs must be freshly verified; the reported 0029 state is not treated as current evidence.

The intended linear revision chain in `main` is:

| File | Alembic revision | Required parent | Migration-specific gate |
|---|---|---|---|
| `0030_tenant_database_assignments.py` | `0030_tenant_db_route` | `0029_single_worker_heartbeat` | Tenant region source values valid; assignment backfill count reconciles |
| `0031_voice_number_routes.py` | `0031_voice_number_routes` | `0030_tenant_db_route` | Existing object-name collisions absent; route table creation verified |
| `0032_workspace_identity_magic_links.py` | `0032_workspace_identity_magic_links` | `0031_voice_number_routes` | Identity/session tables absent; email/token uniqueness and UUID/FK assumptions verified |
| `0033_business_voice_rate_limits.py` | `0033_business_voice_rate_limits` | `0032_workspace_identity_magic_links` | Existing business rows accept default 10 and check range 1–60 |
| `0034_workspace_staff_mappings.py` | `0034_workspace_staff_mappings` | `0033_business_voice_rate_limits` | Composite staff/business key and FK prerequisites verified |
| `0035_message_sent_by_staff.py` | `0035_message_sent_by_staff` | `0034_workspace_staff_mappings` | Message direction values and staff FK assumptions verified |
| `0036_nullable_event_log_conversation.py` | `0036_nullable_event_log_conversation` | `0035_message_sent_by_staff` | Column exists with expected UUID type; nullable alteration rehearsed |
| `0037_booking_slot_overlap_protection.py` | `0037_booking_slot_overlap_protection` | `0036_nullable_event_log_conversation` | Extension permission, status values, buffer defaults, and zero existing occupied-slot overlaps |
| `0038_staff_availability_and_holidays.py` | `0038_staff_availability_and_holidays` | `0037_booking_slot_overlap_protection` | Staff/tenant/business FK prerequisites verified; new schedule tables absent |
| `0039_voice_transcription_consent_and_call_capture.py` | `0039_voice_transcription_consent_and_call_capture` | `0038_staff_availability_and_holidays` | Tenant/business/contact/lead composite FK prerequisites verified |
| `0040_voice_call_booking_turns.py` | `0040_voice_call_booking_turns` | `0039_voice_transcription_consent_and_call_capture` | Voice capture unique key and conversation/appointment FK prerequisites verified |
| `0041_tenant_directory_audit.py` | `0041_tenant_directory_audit` | `0040_voice_call_booking_turns` | Audit objects absent; trigger/function permissions verified |
| `0042_tenant_default_business.py` | `0042_tenant_default_business` | `0041_tenant_directory_audit` | Tenant/business scope integrity; ambiguous multi-business tenants remain unset |
| `0043_outreach_provider_outcomes.py` | `0043_outreach_provider_outcomes` | `0042_tenant_default_business` | No unresolved live `sending` rows; restart-aware phase and ledger checks |
| `0044_outreach_delivery_leases.py` | `0044_outreach_delivery_leases` | `0043_outreach_provider_outcomes` | Lease column/index absent or reconciled; sending-state policy verified |
| `0045_public_demo_chat.py` | `0045_public_demo_chat` | `0044_outreach_delivery_leases` | Demo persistence objects absent; uniqueness/FK/check definitions verified |
| `0046_redundant_index_cleanup.py` | `0046_redundant_index_cleanup` | `0045_public_demo_chat` | Each target index is confirmed redundant with the named unique backing index |

The revision identifiers above are taken from the migration source, not inferred from filename numbering. The migration runner must verify a single linear Alembic head and the exact parent chain before any write.

## Production topology and immutable scope

Re-resolve all live Railway resources immediately before every operation. Previously recorded identifiers are reference points only:
- Project: `0f05f0c4-d65b-4241-ae61-9df34932f86c`
- Environment: `b5878aaf-6cf0-4c5f-8d50-4c89e485cbed`
- API service `agent-platform`: `b7c54fa2-7baa-41af-a1f4-384f5b4a6355`
- Dedicated worker `agent-platform-worker`: `07c11626-fce5-478d-9e26-87ff17eb892d`
- PostgreSQL service `Postgres`: `ef337c55-8e2c-41d2-bb57-703efe1f6d35`

Production is Railway. Staging remains Neon/Render/Cloudflare and must not be used as a migration target or mistaken for production. Do not infer worker identity from API identity or from a deployment label.

## Global fail-closed rules

1. Never use `head`, `heads`, or a moving branch as the migration target. The only intended target is the literal revision `0046_redundant_index_cleanup`, pinned to a reviewed commit SHA.
2. Require exactly one Alembic version row at the expected revision before each migration step. After each step, require exactly one version row at that step's expected revision before allowing the next step.
3. If the database is not exactly at the expected parent, if an object is unexpectedly present/absent, or if any schema/data precondition fails, stop. Do not stamp, repair, skip, downgrade, or continue.
4. Do not run the entire chain as one opaque command without per-revision checkpoints. Execute one revision at a time, recording sanitized before/after evidence. A failed or interrupted step blocks all later revisions until a separate read-only reconciliation determines the exact partial state.
5. Do not automatically retry a migration, downgrade, restore, normalize statuses, or replay provider work after a timeout, disconnect, non-zero exit, or ambiguous result.
6. Never expose DSNs, tokens, credentials, message bodies, phone numbers, recipient addresses, provider payloads, or raw provider IDs in CI/logs/artifacts.
7. CI and rehearsal workflows must never connect to Railway production. Production execution is a separate protected, manually dispatched workflow requiring new explicit authorization after review of the completed preflight.
8. No production deployment or worker restart is implied by a schema migration. Worker restart and producer resumption require separate explicit approval after post-migration verification.
9. No production state change has been performed by preparing this plan.

## Gate 0 — Pin code, deployment topology, and migration graph

Read-only checks:
- Resolve the current active API and worker services independently. Record project/environment/service IDs, active deployment IDs, full release SHAs, regions, replica counts, and deployment states.
- Identify the production database service and verify the application services' configured database target without displaying secret values.
- Pin the exact migration source commit and dependency lockfile used for execution. Compare the migration files at that commit with the reviewed files in this plan.
- Run Alembic history/heads from the pinned source. Confirm the chain from `0029_single_worker_heartbeat` through `0046_redundant_index_cleanup` is linear, each `down_revision` matches the preceding revision, and there is exactly one head at 0046.
- Confirm the deployed API and worker code are compatible with the intermediate schema states or are safely quiesced. Record the worker startup schema guard release SHA.

Hard failure:
- Any service, database, release SHA, environment, migration source, or topology ambiguity; multiple Alembic heads; missing parent; unexpected branch; or source mismatch.

## Gate 1 — Establish database identity and exact starting state

Use a private, short-lived production Railway execution environment with a verified TLS connection. Keep credentials in the platform's secret/environment mechanism; never print or pass a DSN as a command-line argument.

In a transaction set `SET TRANSACTION READ ONLY` before inspection. Verify:
- Expected Railway production database/service and region; reject Neon/staging identity.
- Expected database name, schema, role, server version, and connection target using non-secret metadata.
- Exactly one `alembic_version` row equal to `0029_single_worker_heartbeat`.
- The 0029 baseline objects, including `worker_heartbeats` and its expected index/constraint.
- No objects from 0030–0046 are partially present unless the migration's documented starting-state test explicitly accounts for them. Any partial drift blocks this plan.

Produce a sanitized, timestamped baseline report. If the live revision is not exactly 0029, stop and create a new plan from the observed revision; do not assume that the reported revision remains current.

## Gate 2 — Whole-chain schema and data preflight

Before any mutation, run read-only checks for every migration-specific prerequisite below. Use `to_regclass`, `information_schema`, `pg_constraint`, `pg_index`, extension catalogs, and aggregate conflict queries as appropriate. Do not select or emit customer content. Store counts and boolean/hashed identifiers only where operationally necessary.

### 0030 — Tenant database assignments
- Confirm `tenants.id` and `tenants.default_region_id` exist with compatible types and that `tenant_database_assignments` and its target index do not already exist.
- Count tenants and rows with null/invalid `default_region_id`; validate each value fits the target `home_region_id` type/length.
- Confirm no duplicate tenant IDs (the source key must be unique).
- Rehearse the insert `SELECT id, default_region_id FROM tenants` on a restored copy and prove assignment row count equals the eligible tenant count, with no missing or unexpected tenants.
- Fail on null/invalid source region values, duplicate source keys, object collisions, or count mismatch. Do not invent a fallback region.

### 0031 — Voice number routes
- Confirm `voice_number_routes` and `ix_voice_number_routes_scope` are absent.
- Validate the target column definitions, primary key on `e164`, and status check exactly match the migration.
- This migration creates an empty routing directory; do not populate live phone routes as part of schema migration.
- Fail on name collisions or incompatible pre-existing objects.

### 0032 — Workspace identities and sessions
- Confirm `workspace_users`, `tenant_memberships`, `magic_link_challenges`, `auth_login_tickets`, `workspace_sessions`, and their indexes are absent.
- Verify PostgreSQL UUID support and referenced unique/primary keys, and rehearse all foreign-key and uniqueness definitions.
- Confirm no existing application data must be copied into these new tables; this migration creates empty tables.
- Important: this is schema creation only. It does **not** authorize enabling passwordless/magic-link authentication, changing the workspace login policy, issuing links, or changing API-key authentication. Those are separate application/product decisions and require their own approval.
- Fail on object collisions, type/key incompatibility, or any proposal to enable an auth flow through this migration.

### 0033 — Business voice rate limits
- Confirm `businesses.voice_calls_per_minute` and `ck_businesses_voice_calls_per_minute` are absent.
- Prove every existing business row can accept the server default `10`, and that 10 satisfies the check range 1–60.
- Rehearse PostgreSQL batch-alter behavior and lock duration on a production-like restore; verify the exact resulting column is non-null with default 10 and the check is present.
- Fail if the column/constraint already exists inconsistently or if the migration's table-rewrite/lock profile exceeds the approved maintenance budget.

### 0034 — Workspace-to-staff mappings and audit events
- Confirm both new tables and their indexes are absent.
- Verify `staff(tenant_id, business_id, id)` has the referenced unique/primary key required by the composite foreign key, and `businesses(tenant_id, id)` has the key required by the audit-event FK.
- Confirm UUID types match `staff.id` and all referenced business/staff columns.
- Rehearse FK creation and validate that empty new tables require no data backfill.
- Fail on missing parent keys, type mismatch, object collision, or unexpected existing mappings/events tables.

### 0035 — Message staff attribution
- Confirm `messages.sent_by_staff_id`, `fk_messages_sent_by_staff`, and `ck_messages_sent_by_outbound_only` are absent.
- Verify `messages.direction` exists and inspect distinct values/counts. Existing rows need not be changed because the new attribution column is nullable, but the check must be valid for all future non-null attributions.
- Verify `staff.id` is a valid unique/primary key and UUID-compatible.
- Fail on incompatible direction semantics, missing parent key, or partial prior application.

### 0036 — Nullable event-log conversation
- Confirm `event_logs.conversation_id` exists as UUID and is currently in the expected non-null state; inspect dependent constraints/indexes.
- Rehearse the nullability-only alteration and lock duration. No rows are deleted or backfilled by the upgrade.
- Fail if the column type differs, it is already nullable unexpectedly, or dependencies make the alteration unsafe.
- Do not run the downgrade: its implementation deletes rows with null conversation IDs and source `conversation_sms_composer`.

### 0037 — Booking-slot overlap protection
- Confirm `btree_gist` is available or can be created by the migration role in schema `public`; verify extension ownership/version and operator classes required for text and UUID equality.
- Confirm `appointment_slots` has `tenant_id`, `business_id`, `staff_id`, `starts_at`, `ends_at`, and `status` with compatible types; confirm target buffer columns and constraints are absent.
- Aggregate distinct status values and counts. The new status check allows only `available`, `reserved`, and `booked`; any other existing status is a hard stop.
- Run the migration's exact overlap predicate against existing rows using the proposed default zero-minute buffers. Require zero conflicting pairs among reserved/booked slots for the same tenant/business/staff. Also test representative edge boundaries and timezone conversion in the isolated rehearsal.
- Confirm no duplicate target constraint names and validate that the GiST exclusion expression is accepted by PostgreSQL as immutable.
- Measure lock duration and index-build impact on a production-like copy. Fail on any conflict, missing extension privilege/operator class, unexpected status, missing column, or lock/WAL budget breach. Do not automatically cancel or reschedule appointments to make this pass.

### 0038 — Staff availability and holidays
- Confirm all four new objects (`staff_weekly_schedules`, `staff_time_off`, `business_holidays`, and their indexes) and `staff.schedule_mode`/check are absent.
- Verify the composite `staff(tenant_id, business_id, id)`, `businesses(tenant_id, id)`, and `tenants.id` referenced keys exist with compatible types.
- Rehearse the new FK/check/unique definitions and confirm new tables are empty; no availability or holiday rows are synthesized.
- Fail on missing parent keys, incompatible types, object collisions, or unexpected existing schedule data.

### 0039 — Voice consent and call capture
- Confirm `voice_transcription_consents`, `voice_call_captures`, and their indexes are absent.
- Verify parent keys required by the migration exist: `tenants.id`, `businesses(tenant_id,id)`, `contacts(tenant_id,id,business_id)`, and `leads(tenant_id,business_id,id)`.
- Verify `provider/call_sid` unique keys and UUID/string types match all referenced columns.
- Rehearse all FKs and constraints, including consent outcome/permission/acknowledgement consistency. New tables are empty; do not import or synthesize call records.
- Fail on missing unique parent keys, incompatible types, object collisions, or FK validation errors.

### 0040 — Voice call booking turns
- Confirm `voice_call_turns` and `ix_voice_call_turns_scope` are absent.
- Verify `voice_call_captures(provider,call_sid)` is unique and that `tenants.id`, `businesses(tenant_id,id)`, `conversations(tenant_id,id)`, and `appointments.id` satisfy the referenced keys and compatible types.
- Rehearse all constraints, including turn index 1–100 and 64-character input digest. No call-turn rows are created by this migration.
- Fail on any missing parent key, type mismatch, or object collision.

### 0041 — Tenant directory audit
- Confirm `tenant_database_assignment_audits`, its index, trigger, and trigger function are absent.
- Verify the migration role can create a PL/pgSQL function and trigger.
- Rehearse append-only behavior: INSERT succeeds; UPDATE and DELETE are rejected by the trigger. Do not test against production with writes.
- Fail on pre-existing objects with different definitions or insufficient privileges.

### 0042 — Tenant default business
- Confirm `tenants.default_business_id` and `fk_tenants_default_business` are absent; verify `businesses(tenant_id,id)` is a unique/primary referenced key.
- Aggregate tenant business counts and current defaults. Validate every existing non-null default references a business belonging to the same tenant.
- Predict the backfill: preserve valid existing defaults; set a default only where a tenant has exactly one business; leave tenants with zero or multiple businesses unset. Report counts by outcome without exposing tenant/customer data.
- Rehearse the migration and compare expected outcome counts. Fail on invalid existing defaults, missing composite parent key, or unexpected backfill results. Do not choose defaults for ambiguous multi-business tenants.

### 0043 — Outreach provider outcomes
- Confirm the baseline outreach table/constraint definitions match the migration's assumptions; confirm the new column/table/indexes are absent or are an exact, documented partial state from a previously interrupted attempt.
- Count outreach messages by status and inspect only sanitized metadata for `sending` rows. Require zero `sending` rows before cutover; unresolved provider outcomes must be handled by a separately approved read-only reconciliation process. Do not rely on the migration backfill to resolve live sends.
- Rehearse every autocommit phase independently: metadata column/constraint/table creation; constraint validation; repeatable-read ledger insert and status update; concurrent index creation. Prove the ledger and status transition remain atomic, no duplicate attempt rows are created, and partial failures are detectable.
- Validate the resulting `outcome_unknown` check, primary/foreign/unique/check constraints, and both indexes are valid/ready.
- Fail on any live `sending` row, unknown status, non-matching baseline schema, partial unexplained object, invalid index, or phase failure. Never blindly rerun after an ambiguous outcome.

### 0044 — Outreach delivery leases
- Confirm `delivery_lease_expires_at` and `ix_outreach_messages_delivery_lease` are absent or exact and reconciled.
- Rehearse lease population for any sending rows. Because Gate 0043 requires zero sending rows at cutover, any later sending row indicates producer/quiescence failure and blocks progression.
- Verify timestamp type, index definition/validity, and that the migration's update affects only the intended rows.
- Fail on any unexplained sending row or partial object.

### 0045 — Public demo chat persistence
- Confirm `public_demo_sessions`, `public_demo_messages`, `public_demo_rate_limits`, and all three indexes are absent.
- Rehearse primary/unique/FK/check definitions, including visitor token digest uniqueness, turn-count bounds, role allowlist, and scripted-only reply source.
- Verify the migration creates empty tables and does not enable or expose the public demo endpoint by itself. Application exposure/configuration is separate and requires its own release/security approval.
- Fail on object collisions, incompatible FK types, or any pre-existing data that would be overwritten or merged.

### 0046 — Redundant index cleanup
- Inspect both `ix_businesses_tenant_id` and `ix_contact_channel_consents_lookup` in `pg_index`/catalogs. Confirm each exists, is valid/ready, and is genuinely redundant with the relevant unique-constraint backing index, including column order, expressions, predicates, collation/opclass, and included columns.
- Confirm the unique constraints and their backing indexes remain present and valid.
- Rehearse both `DROP INDEX CONCURRENTLY IF EXISTS` statements on a restored copy and verify no application query plan/latency regression beyond the agreed threshold.
- If an index is missing, invalid, not redundant, has different definition, or supports a dependency, stop and investigate; do not treat `IF EXISTS` as proof that the intended cleanup was safe.

## Gate 3 — Recovery point, restore rehearsal, and capacity

PITR was previously observed disabled and scheduled backups absent; recheck live. The old 2026-12-13 backup is not a fresh pre-migration recovery point.

Before migration:
1. Identify a supported backup/export method that captures the production database immediately before the maintenance window. Record source identity, backup/snapshot ID, start/completion times, retention, consistency guarantees, and exclusions.
2. Restore that exact backup into an isolated non-production database/project. Never restore over production as a rehearsal.
3. Verify database integrity, Alembic revision, schema objects, key row counts, and representative application invariants against the backup manifest.
4. Measure restore duration and confirm the recovery procedure/operator are available during the window.
5. Measure actual free disk, WAL retention/peak, connection headroom, and migration lock duration using a production-like restore. Confirm capacity with margin; total WAL generated during an earlier benchmark is not a substitute for retained-WAL/peak headroom.
6. Keep the restored copy access-controlled and remove it according to the approved retention policy after evidence is captured.

Hard failure: no fresh restorable backup, failed restore rehearsal, uncertain consistency, insufficient disk/WAL headroom, or no tested recovery operator. No waiver is implicit.

## Gate 4 — Quiesce all producers and the separate worker

The production topology has a dedicated API and worker. The worker is not the API.

1. Inventory every producer of writes affected by the chain: API requests, scheduled jobs, inbound webhooks, internal schedulers, external integrations, operator/admin actions, and provider callbacks. Pause/deny each with positive acknowledgement. If any source cannot be paused or observed, stop.
2. Put write-producing API paths into a reviewed maintenance/deny mode. Do not stop the API as a proxy for stopping the worker.
3. Verify no provider HTTP request or active delivery task is in flight. Use worker/task telemetry and provider-side evidence where available; database snapshots alone cannot prove provider drain.
4. Gracefully stop only the dedicated worker service using its freshly resolved service/deployment identity. Verify all worker instances are terminally stopped.
5. Require a fresh durable stopped heartbeat for the correct worker identity and no fresh running heartbeat. A crashed deployment, zero replicas, or stale heartbeat alone is insufficient.
6. Run read-only snapshots for at least 60 seconds, sampling every 5 seconds. Require no new or changed rows in the migration-sensitive tables, stable counts/markers, zero outreach `sending` rows, no active delivery leases/tasks, no fresh running heartbeat, and producer pause confirmations still active.
7. Recheck all producer controls and capture a final database snapshot immediately before each migration step. Any movement, timeout, missing telemetry, or resumed producer fails the gate.

The existing `scripts/verify_outreach_quiescence.py` was previously observed to default to 20 seconds and does not independently prove all producers/provider requests are drained. Extend and test it for this topology. Do not treat it alone as sufficient.

## Gate 5 — Controlled execution: one revision per checkpoint

Execution must be a separate protected, manually dispatched workflow, pinned to the reviewed source SHA and dependency lock. It must not run on push, merge, or deployment.

Before the first write, require all of the following:
- new explicit approval for this exact production target `0046_redundant_index_cleanup` after the complete preflight and restore evidence are reviewed;
- protected production environment approval;
- verified database identity and exact starting revision 0029;
- all 0030–0046 migration-specific preflight checks above passed on the production snapshot and on the isolated restore;
- fresh restorable backup and successful isolated restore rehearsal;
- measured lock, disk, WAL, and connection headroom;
- producers paused, API write paths denied, provider work drained, and dedicated worker stopped with fresh evidence;
- exact linear migration graph and pinned code SHA;
- PostgreSQL advisory lock held by the sole migration runner;
- a final read-only check of expected parent revision and relevant preconditions.

For each revision N in order:
1. Assert the database is exactly at N's declared `down_revision` and only one Alembic version row exists.
2. Run only the exact revision identifier N from the pinned source.
3. On success, open a new read-only connection and verify exactly one Alembic row equals N; verify every object/data invariant listed for N; capture sanitized evidence.
4. Recheck migration-sensitive counts/markers and ensure producers remain paused.
5. Only then authorize the next revision.

A failed, timed-out, disconnected, or ambiguous step halts the sequence immediately. Preserve logs without secrets, keep producers paused and worker stopped, and perform read-only inspection of Alembic revision, constraints, columns, tables, indexes, invalid indexes, and data invariants. No next migration may run until a separate reconciliation plan is reviewed and approved.

Special handling:
- 0037 can fail on pre-existing overlapping reserved/booked slots after earlier DDL statements; the migration transaction and extension side effects must be checked in the isolated rehearsal. Never resolve booking conflicts automatically.
- 0042 is a data backfill; compare exact predicted outcome counts with actual results.
- 0043 uses autocommit boundaries and concurrent index creation; a failure can leave committed partial schema. Inspect each phase before any retry.
- 0046 uses concurrent index drops; after an ambiguous outcome inspect both index catalogs and unique backing constraints before deciding what remains.
- No automatic downgrade. Several downgrade paths are data-destructive or semantically lossy, notably 0036 deletes specific event logs, 0042 removes tenant defaults, and 0043 changes `outcome_unknown` rows and drops the attempt ledger.

## Gate 6 — Final schema and data verification at 0046

Using a new verified read-only connection, require:
- exactly one `alembic_version` row equal to `0046_redundant_index_cleanup`;
- all expected objects, constraints, foreign keys, triggers, functions, and indexes from 0030–0045 exist with exact definitions and are valid;
- 0030 assignment rows reconcile with tenants and valid source regions;
- 0037 exclusion constraint exists and no reserved/booked overlaps remain;
- 0042 defaults match the preserved/single-business-only backfill policy;
- 0043 ledger/status constraint and indexes are valid; no duplicate attempt numbers;
- zero `sending` rows and no active leases/tasks before worker restart;
- 0045 demo tables and constraints exist but no unintended endpoint exposure is inferred;
- the two 0046 redundant indexes are absent while their unique constraints/backing indexes remain valid;
- no unexpected Alembic revisions or unexplained schema objects exist.

Compare sanitized pre/post row counts and invariants for tenants, businesses, staff, messages, event logs, appointment slots, outreach messages, and relevant voice tables. Any unexplained difference fails the gate. Preserve a signed/timestamped evidence bundle.

## Gate 7 — Worker restart, application rollout, and producer resumption

Database completion does not authorize worker restart, API deployment, or enabling new application features.

Obtain separate explicit approval for each operational action. Then:
- restart/deploy only the dedicated worker service with the intended reviewed release SHA;
- verify its schema guard passes, fresh heartbeat appears, and process remains stable without crash-looping;
- execute a controlled non-provider task and prove it completes without sending real outreach;
- verify queue/lease/attempt-ledger consistency and no ambiguous send replay;
- validate API compatibility and health against the final schema;
- resume producers in a controlled order only after operator go/no-go approval and evidence that no duplicate or unknown outreach send can be replayed.

Migration 0032 creates magic-link schema but does not approve enabling passwordless login. Migration 0045 creates demo persistence but does not approve public endpoint exposure. Those application capabilities require independent security/product review.

## Required implementation and CI before this plan is executable

- Replace the old 0042→0044-only assumption with a dedicated read-only 0029→0046 chain preflight.
- Add catalog/data checks for each migration-specific precondition, including 0030 tenant region reconciliation, 0037 overlap detection/extension permissions, 0042 default-business outcome prediction, 0043 sending/ledger checks, and 0046 index redundancy proof.
- Add per-revision before/after checkpointing; never execute an opaque unverified chain.
- Extend separate-service quiescence checks for the current Railway API/worker topology and every producer source.
- Add backup inventory and isolated restore-rehearsal evidence gates.
- Add an exact-target executor with advisory lock, pinned source/dependencies, protected manual approval, sanitized output, no automatic retry/downgrade, and post-step verification.
- Add PostgreSQL integration tests from a clean 0029 restore through 0046, plus migration-specific negative tests: bad tenant region, FK/key mismatch, invalid business rate data, unexpected message direction, nullable event-log drift, overlapping bookings, missing extension privilege, invalid tenant default, legacy sending rows, interrupted 0043 phases, invalid/missing 0046 indexes, and ambiguous execution outcomes.
- Add failure-injection tests proving no subsequent revision runs after a failed checkpoint.
- CI must use disposable PostgreSQL only and must never connect to Railway production or perform production migrations.

## Current decision

**BLOCKED — design only; no production gate is claimed to pass.** The historical report says production was at 0029, but the live revision and all preconditions must be freshly verified. Earlier observations included missing 0043/0044 schema, a worker startup schema-guard failure, PITR disabled/no scheduled backup, and an unsuitable combined-service workflow. Treat these as historical until rechecked. No production migration, service stop/restart, deployment, queue mutation, provider request, or restore has been performed by this plan.
