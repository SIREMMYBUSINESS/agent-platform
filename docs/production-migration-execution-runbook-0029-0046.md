# Production migration execution runbook: 0029 → 0046

## Status and authority boundary

**Execution runbook only. This document is not production authorization and does not dispatch, stop, restart, migrate, restore, or mutate any production resource.** Each production execution window, service restart/deployment, and producer resumption requires separate explicit approval.

The only permitted Alembic target is the literal `0046_redundant_index_cleanup`. Never use `head`, a moving branch, or an unpinned checkout. Production is Railway; staging remains Neon/Render/Cloudflare and is not a production target.

## Current known state — not a fresh preflight

The latest read-only inventory reported `0029_single_worker_heartbeat`, missing 0043/0044 recovery schema, `BLOCKED_SCHEMA`, and a stopped worker with a stale heartbeat. Subsequent Railway logs showed the worker exiting at its recovery-schema guard because the 0043/0044 schema was absent. The sampled API logs showed startup followed by orderly shutdown, but did not establish current API health.

These are diagnostic observations only. They are not execution-time evidence or proof that production remains at 0029. Re-run every preflight immediately before any separately approved operation.

## Non-negotiable safety rules

1. Fail closed on any unexpected revision, object, constraint, index state, row count, active writer, service identity, deployment SHA, timeout, lost connection, non-zero exit, or ambiguous result.
2. Never stamp, skip, downgrade, repair live data ad hoc, normalize outreach statuses, replay provider work, or continue after a failed revision.
3. Execute exactly one Alembic revision per invocation. Verify the recorded revision and that revision's invariants before authorizing the next.
4. A successful process exit is insufficient. Verify independently through a new read-only connection.
5. Never infer quiescence from no human users, a quiet queue, a stopped container, a stale heartbeat, or elapsed time. Account for API, worker, scheduler, webhooks, cron, external producers, provider calls/callbacks, and all database writers.
6. Do not automatically retry after an ambiguous result. Reconcile exact revision/object state first; then obtain a separate decision.
7. Keep secrets, DSNs, message content, recipient/contact data, provider payloads, and raw provider identifiers out of logs and artifacts.
8. CI and rehearsals use disposable PostgreSQL only, never Railway production or staging credentials.
9. A database migration does not authorize code deployment, worker restart, feature enablement, provider request, queue mutation, or producer resumption.

## Phase 0 — Change control and immutable inputs

Record and independently review:

- Exact Railway production project, environment, Postgres service, database identity, region, and connection role.
- API and dedicated worker service IDs, active deployment IDs, full source SHAs, regions, replica counts, and states; resolve the services independently.
- Immutable migration source SHA and dependency lockfile SHA. Confirm reviewed migration files match that SHA.
- Exact Alembic chain from `0029_single_worker_heartbeat` through `0046_redundant_index_cleanup`: one linear chain, one head, every `down_revision` matching its predecessor.
- Deployed API/worker SHAs and compatibility evidence for the starting, every exposed intermediate, and final schema.
- Reviewed executor/workflow topology assumptions. Existing executor documentation describes a combined API/worker deployment, whereas production is now represented by separate API and worker services. Do not dispatch the old combined-service stop controller until its target-selection and quiescence logic has been reviewed and updated for this topology. Never stop the API by assuming it is the worker.

**Stop if** any resource identity, deployment/source SHA, topology, revision graph, or compatibility claim is unproven.

## Phase 1 — Backup and restore-readiness gate

Before DDL, require a fresh, production-consistent backup/snapshot with immutable identifier, timestamp, database identity, and retention confirmation; an isolated restore rehearsal from that exact backup (or documented equivalent recovery point); proof the restored database opens and its revision/critical schema are readable; and explicit acceptance of measured recovery point/time objectives.

A historical backup, a dashboard listing, or an untested backup does not pass. If backup/restore capability is unavailable, **NO-GO**. Do not substitute an untested dump or assume a platform restore will work.

## Phase 2 — Capacity and isolated full-chain rehearsal

Run 0029→0046 on a production-sized isolated PostgreSQL clone with representative row counts and concurrent workload. Capture per revision: duration and transaction age; lock acquisition/mode/waits and blocked sessions; rows scanned/updated/inserted and reconciliation counts; WAL, table/index growth, disk headroom and replication lag; query plans/resource use; timeout behavior; and failure/reconciliation results.

Close the known source-audit blockers with evidence:

- **0037:** exclusion-constraint creation builds a GiST index through table DDL, not a concurrent index build. Prove an explicitly accepted maintenance-window lock budget or deliver and rehearse a reviewed safe redesign. A preflight overlap query alone does not prevent concurrent-write races.
- **0042:** measure and bound tenant/business scan and row updates, WAL, locks, and rollback behavior.
- **0043/0044:** prove provider-outcome ledger/backfill and lease changes preserve at-most-once semantics through interrupted states and `outcome_unknown`. No unresolved legacy `sending` rows may be silently reclassified or resent.
- **0046:** prove recovery after either concurrent index drop completes while Alembic remains at 0045. Verify definitions and validity; concurrent DDL is not covered by ordinary transaction rollback.

**Stop if** a revision exceeds approved lock, duration, WAL, storage, or replication budgets; tests are nondeterministic; or partial/non-transactional recovery is not proven.

## Phase 3 — Live read-only preflight

Immediately before the maintenance window, run the reviewed read-only preflight against the exact Railway production database using verified TLS and a read-only inspection transaction. Require a sanitized, timestamped report proving:

- Railway production identity (not Neon/staging);
- exactly one Alembic version row at the approved starting revision `0029_single_worker_heartbeat`;
- exact linear graph ending at `0046_redundant_index_cleanup`;
- all baseline objects and migration-specific prerequisites in `production-outreach-migration-0043-0044.md`;
- no partial objects, drift, unexpected constraints, invalid indexes, data conflicts, or unaccounted legacy states;
- table sizes, row counts, storage, connection headroom, and PostgreSQL settings within rehearsed budgets;
- current API/worker deployment identities and SHAs matching the approved change record.

The previous `BLOCKED_SCHEMA` report is diagnostic, not a reason to bypass preflight. Missing 0043/0044 objects are acceptable only if the live revision and all parent-state checks prove a clean, exact starting point.

## Phase 4 — Producer and service quiescence

Declare the maintenance window and establish a verifiable write barrier. Inventory and account for public API writes, inbound webhooks, worker/queue consumers, scheduled jobs/cron, upstream submissions, external integrations, in-flight provider calls/callbacks, and manual writers.

Pause producers using separately reviewed controls. Drain in-flight work with observable counters and bounded deadlines. Resolve ambiguous provider outcomes under the at-most-once policy; never retry a message whose provider outcome is unknown.

Quiesce API and worker as **separate** Railway services using exact service/deployment IDs. Independently verify every relevant instance is stopped or prevented from writing and confirm no application writers or relevant transactions remain. A stale heartbeat is not proof of stop; a stopped container is not proof producers/provider work drained. If API downtime is required, explicitly accept and communicate it.

**Stop if** any producer, provider operation, worker, API writer, scheduled task, transaction, or instance state is unknown or active.

## Phase 5 — One-revision-at-a-time execution

| Step | Expected parent | Single target |
|---:|---|---|
| 1 | `0029_single_worker_heartbeat` | `0030_tenant_db_route` |
| 2 | `0030_tenant_db_route` | `0031_voice_number_routes` |
| 3 | `0031_voice_number_routes` | `0032_workspace_identity_magic_links` |
| 4 | `0032_workspace_identity_magic_links` | `0033_business_voice_rate_limits` |
| 5 | `0033_business_voice_rate_limits` | `0034_workspace_staff_mappings` |
| 6 | `0034_workspace_staff_mappings` | `0035_message_sent_by_staff` |
| 7 | `0035_message_sent_by_staff` | `0036_nullable_event_log_conversation` |
| 8 | `0036_nullable_event_log_conversation` | `0037_booking_slot_overlap_protection` |
| 9 | `0037_booking_slot_overlap_protection` | `0038_staff_availability_and_holidays` |
| 10 | `0038_staff_availability_and_holidays` | `0039_voice_transcription_consent_and_call_capture` |
| 11 | `0039_voice_transcription_consent_and_call_capture` | `0040_voice_call_booking_turns` |
| 12 | `0040_voice_call_booking_turns` | `0041_tenant_directory_audit` |
| 13 | `0041_tenant_directory_audit` | `0042_tenant_default_business` |
| 14 | `0042_tenant_default_business` | `0043_outreach_provider_outcomes` |
| 15 | `0043_outreach_provider_outcomes` | `0044_outreach_delivery_leases` |
| 16 | `0044_outreach_delivery_leases` | `0045_public_demo_chat` |
| 17 | `0045_public_demo_chat` | `0046_redundant_index_cleanup` |

For each step:

1. Reconfirm database identity, write barrier, immutable source SHA, and exact expected parent.
2. Acquire the migration advisory lock and prove no competing migration owns it.
3. Invoke Alembic for that one literal revision only, with reviewed source and bounded lock/statement/overall timeouts. The runner must reject `head`, arbitrary revision strings, and multi-revision upgrades.
4. Capture exit status and sanitized execution metadata.
5. Open a new read-only connection and verify exactly one version row equals the just-applied revision.
6. Verify exact columns, tables, constraints, indexes/validity, data invariants, and reconciliation counts using the companion plan and rehearsed per-revision checklist.
7. Record before/after evidence and obtain checkpoint approval before the next revision.

Never batch all 17 revisions into one opaque command. Any failed checkpoint freezes the sequence.

## Phase 6 — Failure and ambiguous-outcome protocol

On timeout, disconnect, process termination, non-zero exit, failed verification, or unexpected object state:

1. Stop. Do not start another migration, retry, downgrade, stamp, repair, restart services, or resume producers.
2. Preserve execution ID, source SHA, intended revision, observed exit status, and sanitized logs.
3. Reconnect read-only and inspect the exact Alembic row and all objects/indexes touched by that revision. For concurrent DDL, inspect each index definition and `indisvalid`/`indisready`.
4. Classify against the failure-injection matrix as fully rolled back, fully applied but unrecorded, partially applied/non-transactional, or unknown.
5. If unknown or outside a rehearsed case, require a separately reviewed recovery plan.
6. Any repair, retry, restore, or downgrade requires new explicit approval for that exact action and target state.

For 0046, if one redundant index was dropped and the other remains while Alembic says 0045, inspect both definitions and unique backing constraints. Use only the rehearsed reconciliation procedure; never drop a unique constraint or act on index names alone.

## Phase 7 — Final schema and application recovery

Keep producers paused and services quiesced until all checks pass:

- Exactly one Alembic version row equals `0046_redundant_index_cleanup`.
- Full read-only schema/invariant checker passes, including 0043/0044 recovery columns, attempt ledger, status/unique constraints, indexes, and leases expected by the worker schema guard.
- Outreach message/attempt states reconcile without exposing content, contacts, or provider payloads. Unknown provider outcomes remain non-retryable; no automatic resend.
- Booking exclusion integrity and tenant/business invariants pass.
- Exact API/worker release SHAs are proven compatible with the final schema.
- Obtain separate approval for API/worker deployment or restart. Start worker only after schema guard passes; verify fresh identified heartbeat, stable process lifetime, and a controlled non-provider task/safe probe.
- Verify API health and DB connectivity independently.
- Re-run read-only recovery inventory; require no schema blockage, stale worker, or ambiguous outreach work.
- Resume producers only after separate explicit approval and confirmation at-most-once policy remains intact.

Do not use a real outreach send as a health check. Do not enable public demo chat or passwordless/magic-link login as a side effect of schema creation.

## Required execution record

Retain access-controlled, sanitized evidence of approvals/window; production resource identities (non-secret IDs); migration source/dependency and app release SHAs; backup/restore rehearsal; preflight; producer/service quiescence; each revision's parent/target/timestamps/exit/read-only verification/checkpoint approver; final schema and API/worker health; and separate producer-resumption approval. Never include credentials, DSNs, customer content, contact details, provider payloads, or raw provider IDs.

## Go/no-go checklist

A production window is **NO-GO** unless every item is explicitly PASS with current evidence:

- [ ] Fresh backup retained and exact-backup restore rehearsal passed.
- [ ] Production identity, deployments, source SHAs, and split-service topology verified.
- [ ] Alembic graph is linear from exact start through exact target 0046.
- [ ] Full-chain production-sized rehearsal and per-revision failure recovery passed.
- [ ] 0037 lock strategy and 0042–0044 backfill/recovery budgets approved.
- [ ] 0046 partial concurrent-index-drop reconciliation proven.
- [ ] Live read-only preflight passes at the exact expected start revision.
- [ ] API, worker, producers, scheduled jobs, provider work, and DB writers quiesced.
- [ ] Protected production approval and separate explicit migration authorization present.
- [ ] One-revision runner, bounded timeouts, advisory lock, and checkpoint verification reviewed.
- [ ] Post-migration schema, worker, API, and recovery verification approved.

Any missing, stale, contradictory, or ambiguous item is **NO-GO**. This runbook does not waive a gate or authorize execution.
