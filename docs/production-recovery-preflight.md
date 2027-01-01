# Production outreach recovery preflight

This is a read-only inventory, not a migration preflight and not a recovery worker.

## Invocation and source provenance

Use the manual **Production recovery inventory (Railway Sandbox)** workflow. Supply the
exact 40-character source commit SHA shown for the active Railway production deployment,
and set `authorize_read_only_recovery_inventory` to `true`. The GitHub `production`
environment approval is also required.

There are two distinct source references:

- **Checker source SHA:** the immutable `github.sha` associated with the workflow dispatch.
  Both test and production jobs explicitly check out this SHA. It identifies the reviewed
  checker/workflow code that actually runs.
- **Production deployment source SHA:** the required operator-supplied input. It is
  validated as 40 hexadecimal characters and recorded in the workflow summary for
  provenance. The workflow does **not** check out this SHA and does **not** independently
  verify it against Railway's active deployment metadata. Confirm it against the active
  Railway production deployment before dispatch.

The production job runs only when the explicit authorization input is `true`, after the
disposable PostgreSQL tests pass and the GitHub `production` environment approval is granted.

The runner creates a short-lived Railway Sandbox with `networkIsolation: PRIVATE`,
injects only the production Postgres URL, its CA certificate, and the worker's expected
service/region identity, transfers the checker from the reviewed workflow-run checkout,
runs it, and destroys the Sandbox. It does not create a persistent Railway service or
public domain.

## Read-only guarantees

- PostgreSQL connection uses `sslmode=verify-full` and the injected Railway CA.
- The first database transaction command is `SET TRANSACTION READ ONLY`.
- `transaction_read_only` is verified before any inventory query.
- A 20-second statement timeout bounds database work.
- The checker executes only catalog and aggregate `SELECT` queries after setting
  transaction read-only. It explicitly rolls the transaction back after collecting.
- No message content, contact details, payloads, provider credentials, or individual
  customer identifiers are emitted.
- No retries, claims, lease changes, message status changes, provider calls, migrations,
  deployment operations, or worker restarts are performed.

## Report semantics

The report includes the exact Alembic version row(s), the 0043/0044 schema columns and
constraints, the heartbeat matching the expected Railway worker service ID and region,
queue counts by status and domain/status, due waiting tasks, retrying tasks, and long-running
`running` queue tasks. Queue tasks do not have a lease-expiry column in the current model;
the stale-running count is therefore an age-based diagnostic, not proof that a queue lease
expired.

Outreach message states and delivery-attempt outcomes are counted independently. Ambiguous
provider outcomes are surfaced separately: `outcome_unknown`, `sending` after the durable
provider-call-start marker, and claimed attempts with a call-start marker but no finish.
Expired `sending` leases with no call-start marker are reported separately. None are retried
or modified.

`overall_status` is an evidence classification:
- `BLOCKED_SCHEMA`: the 0043/0044 contract or expected revision lineage is missing.
- `WORKER_UNHEALTHY`: no fresh, running heartbeat matches the expected worker identity.
- `REVIEW_REQUIRED`: ambiguous provider outcomes or stale running queue work exists.
- `WORK_PENDING`: retryable or due queue work exists without the preceding blockers.
- `HEALTHY_NO_AMBIGUOUS_WORK`: all inspected contracts are present and no pending/ambiguous work was found.

A successful workflow means the checker produced a verified read-only report. It does not
mean production is ready for migration or outreach resumption. Any production mutation,
migration, deployment, restart, queue action, or provider action requires separate explicit
authorization and its own preflight.
