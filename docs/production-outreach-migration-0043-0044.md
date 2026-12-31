# Production outreach recovery migration: 0042 → 0044

## Status and scope

**Design/preflight procedure only. Not an executable authorization and not evidence that any production gate has passed.**

This procedure is separate from the existing production migration workflow and is scoped only to:
1. 0043_outreach_provider_outcomes
2. 0044_outreach_delivery_leases

The exact Alembic target is 0044_outreach_delivery_leases. Never use head, upgrade heads, or continue into 0045/0046.

Live production topology to verify again at execution time:
- Railway project: 0f05f0c4-d65b-4241-ae61-9df34932f86c
- Railway environment: b5878aaf-6cf0-4c5f-8d50-4c89e485cbed
- API service agent-platform: b7c54fa2-7baa-41af-a1f4-384f5b4a6355
- Dedicated worker service agent-platform-worker: 07c11626-fce5-478d-9e26-87ff17eb892d
- Postgres service: ef337c55-8e2c-41d2-bb57-703efe1f6d35

These are expected identifiers, not a substitute for resolving live service/deployment identity immediately before an operation. Never use the API service ID as the worker ID.

## Non-goals and hard boundaries

- No staging resources; staging remains Neon/Render/Cloudflare.
- No production deployment, service restart, worker scale change, queue mutation, provider request, or migration is performed by this document.
- No migration beyond 0044; do not apply 0045 or 0046.
- No automatic retry, downgrade, database restore, status normalization, or blind rerun after an ambiguous result.
- No credentials, DSNs, tokens, provider payloads, or message content in logs/artifacts.
- A green Railway deployment state or stopped worker process alone is not proof of queue/provider quiescence.

## Gate 0 — Pin the exact application release and migration graph

1. Read active Railway production API and worker deployments independently. Record each service ID, deployment ID, full release SHA, region, and state. Stop if identities change during preflight or deployed code is incompatible with the reviewed migration source.
2. Check out that exact 40-character production release SHA. Do not build migration source from a moving branch.
3. Inspect Alembic heads and history from 0042_tenant_default_business through 0044_outreach_delivery_leases. Verify 0043 has down_revision 0042_tenant_default_business; verify 0044 has down_revision 0043_outreach_provider_outcomes; verify the target resolves to the exact revision ID 0044_outreach_delivery_leases.
4. The only accepted starting revision is exactly 0042_tenant_default_business. If the database reports any other revision—including 0043 or 0044—stop and create a separate reconciliation plan. Do not infer revision from column presence.
5. Verify deployed code includes the PR #243 startup schema guard and record the worker release SHA.

## Gate 1 — Verified read-only production database identity and revision

Use a private, short-lived Railway Sandbox in the production environment. Railway supplies the production database connection and TLS verification. Do not print or pass the DSN on a command line. Use exact release dependencies and a reviewed checker from this branch.

The checker must:
1. Open a database connection with certificate verification enabled.
2. Start a transaction and immediately issue SET TRANSACTION READ ONLY.
3. Verify current_database() = railway, current_user = postgres, current_schema() = public, and confirm the connection is to the expected Railway production environment/service. Verify database region eu-west-1 and reject any staging host or Neon identity.
4. Read all alembic_version rows and require exactly one row equal to 0042_tenant_default_business.
5. Read required baseline objects and confirm 0043/0044 objects are absent: outreach_messages.provider_call_started_at; outreach_messages.delivery_lease_expires_at; outreach_delivery_attempts; and the validated ck_outreach_messages_status constraint that includes outcome_unknown.
6. Emit a sanitized report with database identity, revision, schema-object presence, read-only status, and timestamp. Never include connection strings or message bodies.
7. End the read-only transaction and close the connection.

If any expected object is partially present, revision is not exactly 0042, connection identity is ambiguous, or read-only mode cannot be proven, stop. Do not repair drift in this procedure.

## Gate 2 — Inspect outreach rows and delivery-attempt ledger without writes

Run checks in a separate read-only transaction, before any service pause and again after quiescence:
- Count outreach_messages grouped by status, including sending, scheduled, sent, delivered, failed, dry_run, and unexpected statuses.
- For sending rows, report only safe identifiers (hash message UUIDs in reports), tenant/business scope, attempts, created/updated timestamps, and provider-call-start marker presence if that column exists. Do not output message content, phone numbers, recipient addresses, or provider payloads.
- Check whether outreach_delivery_attempts exists with to_regclass. At exact revision 0042 it should not exist. If it exists, report schema drift and stop; do not assume its schema. If a later revision is ever handled by a separately approved reconciliation procedure, inspect attempt number, outcome, call-start/finish timestamps, provider message ID presence (boolean only), and error code without exposing provider identifiers.
- Record total row count and maximum created_at/updated_at markers for repeated-snapshot comparison.
- Do not update sending rows or manufacture attempt rows during preflight.

**Data gate:** Any row in sending is a stop condition for this run. Resolve its provider outcome through a separately reviewed, read-only reconciliation path. Do not let migration 0043 silently convert unresolved live sends during a cutover. Proceed only after the sending set is zero and remains zero throughout observation.

## Gate 3 — Establish a real recovery point and prove restoration readiness

PITR was previously observed disabled and no scheduled backup was configured. The old 2026-12-13 backup is not a fresh pre-migration recovery point. Recheck these facts live; do not assume they changed.

Before proceeding:
1. Identify a Railway-supported backup/export mechanism that captures production at a known timestamp immediately before the maintenance window. Record backup/snapshot ID, source identity, creation/completion timestamps, retention, and transactional consistency.
2. Confirm the recovery point includes schema and all rows needed for application recovery; document exclusions.
3. Restore that exact backup to an isolated non-production database/project. Never restore over production as a rehearsal.
4. Verify the isolated restore is accessible, has the expected schema and Alembic revision, and passes integrity plus outreach table/row-count checks against the backup manifest.
5. Record tested restore duration, operator, backup ID, and sanitized evidence. Restrict access and remove the isolated restore according to approved retention policy.
6. Confirm sufficient free disk and WAL capacity for the migration/recovery window. Use measured retained-WAL/peak usage and actual volume limit; do not extrapolate from total generated WAL bytes alone.

If no fresh backup can be restored and verified, this gate fails. A waiver is not equivalent to recovery readiness and must not be silently accepted by this migration path.

## Gate 4 — Prove producers and provider work are quiescent for the separate-service topology

This is a two-service operation. Control the worker using the exact worker service ID; the API is not the worker.

1. Identify and pause every source that can enqueue/trigger outreach: scheduled jobs, inbound webhooks, API submissions, internal schedulers, external integrations, and operator/admin actions. Record the control and positive acknowledgement from each source. If any producer cannot be paused or measured, stop.
2. Put API outreach-producing paths into explicit maintenance/deny mode, or stop the API only if the approved maintenance plan requires it. Keeping API online is acceptable only if it is proven unable to create or dispatch outreach work during migration. Low traffic is not proof.
3. Verify no provider HTTP request is in flight and no active delivery task is executing. Database row counts alone cannot prove this; use worker task/lease telemetry and provider-side evidence where available.
4. Gracefully stop or scale only the dedicated agent-platform-worker service to zero using its exact current deployment/service identity, then verify every worker instance is terminally stopped. Do not remove the API deployment to stop the worker.
5. Require the worker's durable stopped heartbeat to be fresh and ensure there are no fresh running heartbeats. Because the worker was observed crashed, a stale heartbeat or zero replicas is insufficient; the controlled stop must produce and verify expected shutdown evidence, or a separately reviewed mechanism must prove no worker process is alive.
6. Run repeated read-only database snapshots for at least 60 seconds, sampling every 5 seconds. Require zero sending rows; no new outreach rows; stable total row count and latest creation/update markers; no active delivery leases/tasks; no fresh running worker heartbeat; fresh stopped heartbeat from the exact worker identity; and producer pause confirmations still active.
7. Capture a final snapshot immediately before migration. Any count/marker/heartbeat movement, timeout, missing telemetry, or source resuming work fails the gate.

The existing scripts/verify_outreach_quiescence.py is a useful starting point, but currently requires a stopped heartbeat and zero sending rows, samples for only 20 seconds by default, and does not independently prove every upstream producer/provider request is drained. Extend and test it for this separate-service topology; do not treat the current checker alone as sufficient.

## Gate 5 — Execute only 0043 and 0044

Execution must be a separate, manually dispatched, protected workflow; never a push/merge/deploy trigger.

Before any mutation, require:
- new explicit execution approval after the read-only preflight report is reviewed;
- protected GitHub production environment approval;
- exact production API/worker release SHA and live service/deployment identities;
- verified fresh backup plus successful isolated restore rehearsal;
- measured WAL/disk headroom;
- proven producer/provider quiescence and exact worker stop evidence;
- exact starting Alembic revision 0042;
- exact source graph 0042 → 0043 → 0044;
- PostgreSQL advisory lock preventing concurrent migration runners;
- final read-only identity/revision/schema/data check immediately before migration.

Run Alembic with exact target 0044_outreach_delivery_leases, using reviewed source SHA and pinned dependencies. This target applies 0043 then 0044 because of the declared dependency chain. Never target head.

Migration 0043 uses an autocommit block: metadata changes, constraint validation, legacy backfill transaction, and concurrent index creation have separate commit boundaries. A failed command can leave partial but restart-aware schema state. Do not blindly retry from the beginning. On timeout, connection loss, or non-zero exit, stop and inspect actual revision, constraints, tables, indexes, and row outcomes read-only before preparing another attempt.

No automatic downgrade is allowed. The 0043 downgrade maps outcome_unknown to failed and drops the attempt ledger, so it is not a safe automatic rollback. Recovery from a failed migration is a separately approved restore/reconciliation decision.

## Gate 6 — Verify exact post-migration state before worker restart

Using a new verified read-only database connection, require:
- exactly one alembic_version row equal to 0044_outreach_delivery_leases;
- provider_call_started_at and delivery_lease_expires_at exist with expected timestamp types;
- outreach_delivery_attempts exists with expected primary key, foreign key, unique (message_id, attempt_number), and outcome check constraint;
- ck_outreach_messages_status is present, validated, and permits outcome_unknown;
- both 0043 indexes and the 0044 lease index exist, valid and ready;
- zero sending rows;
- no duplicate attempt numbers per message;
- no unexpected revisions, tables, or migration side effects beyond 0043/0044.

Store a sanitized report and compare pre/post outreach counts. Keep producers paused and worker stopped until this report passes.

## Gate 7 — Worker restart is a separate operation

A successful database migration does not authorize worker restart or deployment. Obtain separate explicit approval, then deploy/restart only the dedicated worker service with the intended release SHA. Verify schema guard passes, a fresh heartbeat appears, the worker remains stable without a crash loop, and a controlled non-provider test task completes without creating a real outreach send. Confirm queue and attempt-ledger consistency.

Do not test by replaying an ambiguous provider send. Resume producers only after worker health and the operator's final go/no-go decision.

## Required implementation and test work before use

- Add a dedicated read-only outreach migration preflight checker accepting only exact revision 0042 and validating 0043/0044 graph/schema expectations.
- Add safe sending and optional attempt-ledger inspection without recipient/message/provider payload exposure.
- Add separate-service quiescence control/checking using the actual worker service ID, without removing the API deployment as a proxy for stopping the worker.
- Add backup inventory and restore-rehearsal evidence gates; fail closed without a verified recovery point.
- Add exact-target 0044 executor with advisory lock, release SHA pinning, sanitized output, no automatic retry/downgrade, and post-migration verification.
- Add mocked Railway control-plane tests and PostgreSQL integration tests for fresh 0042 → 0044, interrupted 0043 phase recovery, concurrent producers, sending rows, and ambiguous migration outcomes.
- Ensure CI never accesses Railway production or runs migrations.
- Keep this procedure independent of the existing 0029 → 0046 workflow until a separate review reconciles overlapping controls.

## Current decision

**BLOCKED — design only.** Previously observed production facts include missing 0043/0044 objects, a worker startup schema-guard failure, PITR disabled, no scheduled backup, and an unsuitable combined-service migration workflow. Reverify before execution. This document does not assert that any gate currently passes.
