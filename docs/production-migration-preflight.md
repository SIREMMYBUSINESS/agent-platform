# Production migration preflight

The `Production database migration preflight` workflow is a **read-only**
production check. It does not apply migrations, stop Railway services, or
change Railway configuration.

## GitHub configuration required

1. Create or verify a GitHub Actions environment named `production`.
2. Configure required reviewers for that environment. Do not rely on the
   environment name alone as an approval gate.
3. Add `PRODUCTION_DATABASE_URL` as an environment secret in `production`.
   Use the Railway Postgres **public TCP proxy** URL because GitHub-hosted
   runners cannot resolve Railway private-network hostnames. The URL must
   enforce `sslmode=verify-full`; the application rejects production
   connections without certificate verification.
4. Do not put the URL in repository variables, workflow YAML, command-line
   arguments, artifacts, or logs.

The workflow sets the production region identifiers to the reviewed existing
configuration: `eu-west-1`. It generates a temporary, non-persisted
`WORKSPACE_SESSION_DIGEST_KEY` because application settings require one even
though this read-only check does not use workspace sessions.

## Running the preflight

From GitHub Actions, select **Production database migration preflight** and
run it manually. Supply the exact 40-character commit SHA deployed to Railway
production. The default is the currently reviewed deployment commit
`468bd31b9fdec5a6aa6dd2380cc89aaa08a33896`.

The workflow:

- checks out that exact source commit;
- verifies the Alembic head/history;
- connects using the protected environment secret;
- checks the expected starting revision `0029_single_worker_heartbeat`;
- checks tenant region eligibility, active appointment-slot overlaps,
  unsupported slot statuses, and outreach rows in `sending`;
- reports whether `btree_gist` is already installed (informational only).

The SQL transaction is explicitly read-only. A failed or unexpected check
stops the workflow.

## What this workflow deliberately does not do

It does **not** run `alembic upgrade head`. It does not restart or stop the
Railway API/worker service. The production API and outreach worker currently
share one Railway service, so a migration must not be started while the worker
may be claiming or processing outreach.

A separate, reviewed execution mechanism is required after the preflight:
confirm a fresh backup or explicitly accept the backup gap; arrange the
maintenance pause for the combined API/worker service; inspect the outreach
backlog and ambiguous provider outcomes; then run the migration once and
verify revision `0045_public_demo_chat` and the resulting schema. Never use
this read-only workflow as a migration runner.
