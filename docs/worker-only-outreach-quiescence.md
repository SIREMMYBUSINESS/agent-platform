# Worker-only outreach pause and migration quiescence

## Purpose and non-goals

This runbook describes the evidence required before a future production
migration. The checker is read-only: it does not pause producers, stop
services, change replicas, or execute migrations.

## Mandatory prerequisites — currently NOT SATISFIED

### 1. Dedicated worker topology

Production currently starts the worker in the background and the API in the
foreground inside the same `agent-platform` Railway service replica. Scaling
that service to zero stops both processes. The existing `Dockerfile.worker`
does not mean a dedicated production worker service exists.

A separately managed Railway worker service must be created from
`Dockerfile.worker`, and the API service must be changed to run only
`python -m app.runtime_entry api`. This requires separate infrastructure and
deployment authorization. Do not use this runbook until the split is verified.

### 2. Global producer pause — IMPLEMENTED IN APPLICATION CODE

The application now has a fail-closed `OUTREACH_SUBMISSIONS_ENABLED` setting.
It defaults to `false` when absent. The HTTP gate rejects write requests for
campaign creation/activation, recipient selection, message scheduling and
execution, enrollment, triggering, replies, retry/reconciliation, outbound
voice calls, human outbound SMS composition, and vertical overdue-outreach
enrollment. It returns HTTP 503 with
`Retry-After: 300`; read paths, campaign pause/archive, and delivery-state
callbacks remain available. The durable queue service independently rejects
new `outreach` domain enqueue operations before database access. Regression
tests cover each known HTTP producer family and the durable queue boundary.

Set the flag explicitly to `true` on both API and worker only when normal
outreach submissions are intended. Set it to `false` on both services for the
maintenance window. Missing configuration is a pause, not an implicit allow.
This is an application-level producer gate; it does not stop already queued
work or an in-flight provider call. The dedicated worker must still be drained
and scaled to zero under the separately approved operational sequence below.
Do not claim quiescence from the flag alone.

### 3. Backup and control-plane evidence

The known backup gap must be closed by a successful restore rehearsal and
independent verification before migration authorization. An operator
acknowledgement is not a substitute for a restorable backup.

The Railway control plane must independently show zero running replicas for
the dedicated worker service and at least one healthy API replica. The SQL
checker cannot prove replica counts.

## Required sequence after all prerequisites are separately approved

1. Set the implemented `OUTREACH_SUBMISSIONS_ENABLED=false` control and verify
   the API rejects every outreach producer path. Confirm no background
   producer bypasses the same gate.
2. Record exact API and worker Railway service IDs, deployment IDs, release
   SHAs, and replica counts. Confirm the API has a healthy instance.
3. Scale only the dedicated worker service to zero. Do not change the API
   service or PostgreSQL.
4. Allow graceful worker shutdown. Verify the exact worker service ID's
   heartbeat becomes `stopped`.
5. Independently verify the dedicated worker has zero running instances and
   the API still has at least one healthy instance.
6. Run the checker with:
   - `DATABASE_URL_FILE` pointing to a read-only database credential file;
   - `PRODUCTION_WORKER_SERVICE_ID` set to the exact dedicated worker's
     Railway service ID (the value used by `RAILWAY_SERVICE_ID` in the worker);
   - `PRODUCTION_API_HEALTH_URL` set as protected production environment
     configuration, not embedded in this runbook.
7. Require a fresh successful checker result immediately before migration.
   Keep the producer pause in place for the entire migration window.

## Checker behavior

The checker takes repeated database snapshots over 20 seconds by default. It
requires:

- the expected database identity;
- the exact worker ID to have a recent `stopped` heartbeat;
- **zero fresh `running` heartbeat rows across the entire
  `worker_heartbeats` table**, including rows with different worker IDs;
- zero `outreach_messages` rows in `sending` state;
- unchanged total outreach row count and latest `created_at` across samples;
- unchanged target worker `heartbeat_at` across samples;
- the configured API health endpoint to return HTTP 200 and
  `{"status":"ok"}` before and after observation.

Migration must also have separate Railway control-plane evidence for replica
counts and a verified producer pause. A SQL PASS alone is insufficient.

## Read-only invocation

After all prerequisites and separate operational authorization are satisfied:

```bash
: "${PRODUCTION_WORKER_SERVICE_ID:?set protected worker service ID}"
: "${PRODUCTION_API_HEALTH_URL:?set protected API health URL}"
python scripts/verify_outreach_quiescence.py \
  --worker-id "$PRODUCTION_WORKER_SERVICE_ID" \
  --api-health-url "$PRODUCTION_API_HEALTH_URL"
```

The checker requires `DATABASE_URL_FILE`; it does not accept a DSN on the
command line. It starts every sample transaction with
`SET TRANSACTION READ ONLY`. Never print or paste credentials into logs or
chat.

## Failure handling

Any non-zero result blocks migration. Ambiguous `sending` rows require
provider-outcome reconciliation; do not reset them or retry ambiguous sends
merely to obtain a PASS. A missing, stale, or running heartbeat, any other
fresh running heartbeat, changed outreach rows, an unhealthy API, a live
worker replica, or an unverified producer pause blocks migration.

Do not automatically resume the worker or retry a migration after failed
verification. Investigate and obtain separate authorization.

## Explicit exclusions

This PR does not create a Railway service, alter production start commands,
change replicas, stop a process, access production PostgreSQL, run SQL against
production, run a migration, or deploy anything.
