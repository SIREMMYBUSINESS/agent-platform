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
- The protected GitHub secret remains named `RAILWAY_TOKEN` for the existing
  GraphQL scripts, which send it as an HTTP Bearer token. For this workspace-token
  configuration, the preflight workflow maps that secret to the SDK's documented
  `RAILWAY_API_TOKEN` variable and supplies the exact `RAILWAY_PROJECT_ID` and `RAILWAY_ENVIRONMENT_ID`.
  It deliberately leaves the SDK's `RAILWAY_TOKEN` variable unset because that
  variable is interpreted as a project token and takes precedence.
- The pinned Railway Sandbox SDK (`railway@3.23.1`) supports account/workspace
  tokens through `RAILWAY_API_TOKEN`; those tokens require an explicit
  `RAILWAY_ENVIRONMENT_ID`. The runtime guard rejects missing credentials,
  ambiguous `RAILWAY_TOKEN` configuration, or an unexpected environment ID.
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

## Railway token consumers

- GraphQL deployment stop, restoration, and token-diagnostic scripts keep using
  the protected `RAILWAY_TOKEN` secret as a Bearer token. No token value is logged.
- Railway CLI workspace-level operations receive the same protected secret under
  `RAILWAY_API_TOKEN`, with both `RAILWAY_PROJECT_ID` and `RAILWAY_ENVIRONMENT_ID` set explicitly. Do not set
  both CLI token variables in one process.
- The `railwayapp/config` GitHub Action explicitly requires a project token.
  Its read-only IaC plan therefore uses a separate `RAILWAY_PROJECT_TOKEN` secret
  in the `railway-iac-plan` environment, scoped to `LEADCLOSE.AI / deployment`.
  If that secret is absent, the plan step is skipped with a visible notice; the
  CLI ownership inspection remains read-only and still runs.
- Keep any previous Railway credential active until all consumers have been
  verified. This change does not revoke, rotate, or modify any Railway credential.

## Before the first authorized run

1. Confirm the protected GitHub `production` environment still requires reviewer
   approval.
2. Confirm `RAILWAY_TOKEN` is present as a secret available to that environment
   and is the intended workspace token.
3. Confirm the protected `RAILWAY_PROJECT_ID` and `RAILWAY_ENVIRONMENT_ID` constants in the workflow match
   the exact `LEADCLOSE.AI / deployment` environment.
4. Confirm the existing Railway service names and variable references remain
   `Postgres.DATABASE_URL`, `agent-platform.DATABASE_SSL_ROOT_CERT_B64`, and
   `agent-platform.WORKSPACE_SESSION_DIGEST_KEY`.
5. Review the exact `release_commit` being checked. The source-graph job requires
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
