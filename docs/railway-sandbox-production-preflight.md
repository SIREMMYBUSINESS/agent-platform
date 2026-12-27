# Railway Sandbox production database preflight

This runbook describes the manual, read-only production database check implemented by
`.github/workflows/railway-production-db-preflight.yml`.

## Safety gates

- The workflow is manual-only (`workflow_dispatch`); it has no push, pull-request,
  schedule, or deployment trigger.
- `authorize_production_preflight` defaults to `false`. With the default value,
  the production database job is skipped.
- Setting that input to `true` is an explicit request to run the read-only check.
  The job then enters the protected GitHub `production` environment and waits for
  its configured reviewer approval before accessing the Railway token.
- The Railway token must be a **project token scoped only to the
  `LEADCLOSE.AI / deployment` environment**, stored as the `RAILWAY_TOKEN`
  secret available to the protected GitHub `production` environment.
- The job creates one short-lived Railway Sandbox with `networkIsolation: PRIVATE`.
  It publishes no domain and creates no Railway service, deployment, volume, or
  checkpoint.
- Railway resolves the existing `Postgres.DATABASE_URL`,
  `agent-platform.DATABASE_SSL_ROOT_CERT_B64`, and
  `agent-platform.WORKSPACE_SESSION_DIGEST_KEY` references inside the sandbox.
  The database URL and certificate are not exported to the GitHub runner.
- The runner transfers only the tracked checker source required from its checkout.
  It does not copy local environment files or a GitHub credential into the sandbox.
- The sandbox runs only `python -m app.runtime_entry preflight`, which calls
  `scripts/production_migration_preflight.py`. It must emit the exact
  `READ_ONLY_PREFLIGHT=PASS` marker and exit successfully.
- The workflow never invokes `runtime_entry migrate`, Alembic upgrade, SQL write
  statements, Railway IaC apply, or a service deployment.
- The sandbox is explicitly destroyed in a `finally` block. Its five-minute idle
  timeout is a secondary cleanup bound if the runner is interrupted.

## Before the first authorized run

1. Confirm the protected GitHub `production` environment still requires reviewer
   approval.
2. Confirm `RAILWAY_TOKEN` is present as a secret available to that environment
   and is a Railway **project token** scoped to the exact `deployment` environment.
   Do not use an account-wide token.
3. Confirm the existing Railway service names and variable references remain
   `Postgres.DATABASE_URL`, `agent-platform.DATABASE_SSL_ROOT_CERT_B64`, and
   `agent-platform.WORKSPACE_SESSION_DIGEST_KEY`.
4. Review the exact `release_commit` being checked. The source-graph job requires
   exactly one head, `0046_redundant_index_cleanup`, and verifies the history from
   `0029_single_worker_heartbeat`.

## Dispatch behavior

- Leave `authorize_production_preflight=false` for a source-graph-only run.
- Only set it to `true` after explicit authorization for that specific production
  read-only database preflight. The protected environment reviewer approval is a
  separate required gate.
- A successful database job means only that the read-only preflight checks passed
  at that time. It does not authorize or perform a production migration.
- If the workflow fails or sandbox cleanup cannot be confirmed, inspect Railway's
  Sandboxes view and confirm the sandbox is destroyed before retrying.

The workflow is deliberately separate from the Railway IaC plan/apply workflow and
from the existing production service configuration. Do not apply the
`agent-platform-production-preflight` service-creation plan when using this path.
