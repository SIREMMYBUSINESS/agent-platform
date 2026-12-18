# Worker-only outreach pause and migration quiescence

## Purpose and non-goals

This runbook replaces production deployment removal with a worker-scoped pause.
It must never scale the API service to zero, remove an API deployment, or stop
PostgreSQL. The quiescence checker is read-only; it does not pause or resume a
service and it does not execute migrations.

## Mandatory topology prerequisite

The current production service topology is not independently pausable: the
live `agent-platform` service start command launches
`python -m app.runtime_entry worker` in the background and then execs the API
in the same Railway service replica. Scaling that service to zero stops both
processes.

The repository already contains a dedicated worker image, `Dockerfile.worker`,
whose entry point is `app.workers.railway_entry worker`. Before using this
runbook, a separately managed Railway worker service must be created from that
image and verified healthy, and the API service must be changed to run only
`python -m app.runtime_entry api`. Those are separate, explicitly authorized
infrastructure/deployment actions; this PR does not perform them.

Do not attempt a worker-only pause while the API and worker still share a
Railway service. Do not use `deploymentRemove` as a substitute.

## Pause sequence (after topology split is separately approved)

1. Pause upstream outreach submissions and any producer that can create
   `outreach_messages` rows. Keep the API service running and healthy.
2. Record the exact API and worker Railway service IDs, deployment IDs, commit
   SHAs, and replica counts. Confirm the API has at least one healthy instance.
3. Scale only the dedicated worker service to zero replicas using the reviewed
   Railway control-plane operation. Do not change the API service.
4. Allow graceful worker shutdown. The worker's existing scheduler shutdown
   path calls `SQLWorkerHeartbeatRepository.stop()`, recording
   `worker_heartbeats.status='stopped'` and a final `heartbeat_at`.
5. Confirm the dedicated worker service has zero running instances and the API
   service still has at least one healthy instance. This is a separate
   Railway-control-plane observation; the SQL checker does not infer replica
   counts from database state.
6. Run `scripts/verify_outreach_quiescence.py` with the exact worker service ID,
   API `/health` URL, and a read-only `DATABASE_URL_FILE`. The checker takes
   repeated database snapshots over 20 seconds by default. It requires:
   - expected database identity;
   - a fresh heartbeat row for the exact worker ID with status `stopped`;
   - zero rows in `outreach_messages` with status `sending`;
   - stable total row count and latest `created_at` across every sample;
   - unchanged worker `heartbeat_at` across every sample;
   - API `/health` returns HTTP 200 and `{"status":"ok"}` before and after.
7. Keep upstream submissions paused for the entire migration window. A PASS
   is time-bounded evidence, not a permanent lock; rerun the checker immediately
   before migration if any pause or producer state changes.

## Read-only execution

The checker requires `DATABASE_URL_FILE` and does not accept a DSN as a command
argument. It starts every sample transaction with `SET TRANSACTION READ ONLY`.
It never updates heartbeat rows, changes outreach rows, alters service
replicas, or invokes an Alembic command.

Example (run only after the topology prerequisite and separate operational
authorization are satisfied):

```bash
python scripts/verify_outreach_quiescence.py \
  --worker-id "$PRODUCTION_WORKER_SERVICE_ID" \
  --api-health-url "https://agent-platform-deployment.up.railway.app/health"
```

Do not print, echo, or paste database URLs or credentials into logs or chat.

## Failure handling

Any non-zero result blocks migration. In particular:
- `sending` rows require reconciliation of provider outcomes; do not reset them
  or retry ambiguous sends merely to obtain a PASS.
- A missing, stale, or `running` heartbeat means graceful worker shutdown was
  not proven.
- A changed outreach row count or `created_at` means intake is not quiescent.
- An unhealthy API means the API-preservation condition failed.
- A worker replica still running blocks migration even if the database checks
  happen to pass.

Do not automatically resume the worker or retry a migration after a failed
verification. Investigate and obtain separate authorization.

## Explicit exclusions

This PR does not create a Railway service, alter production start commands,
change replicas, stop a process, access production PostgreSQL, run SQL against
production, run a migration, or deploy anything.
