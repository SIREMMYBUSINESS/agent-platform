# Approval-gated production migration executor

This workflow prepares a one-shot migration path without creating a permanent
Railway service. It is separate from the read-only preflight. Passing the
source-graph or read-only preflight does not authorize a migration.

## Execution architecture

- GitHub Actions manual dispatch only; no push, merge, schedule, or deploy
  trigger.
- The workflow checks out the exact 40-character production release SHA and
  validates its Alembic graph has exactly one head:
  `0045_public_demo_chat`, continuous from
  `0029_single_worker_heartbeat`.
- A separate protected `production` environment approval is required before
  the database job can run.
- The migration runs in a private, ephemeral Railway Sandbox. Railway resolves
  the Postgres URL, PostgreSQL CA, and workspace digest key inside the Sandbox;
  secrets are not passed to the GitHub runner.
- The deployed release's application code and migrations are transferred from
  the exact requested SHA. The reviewed executor script comes from the
  workflow branch under review.
- The Sandbox is destroyed in a `finally` cleanup path. A cleanup failure is
  a hard failure and must be investigated before another attempt.
- No permanent Railway service, volume, domain, or production service
  configuration is created or changed.

## Required manual gates

All three dispatch booleans default to false:

1. `authorize_production_migration`: explicit authorization for this one-shot
   migration attempt.
2. `confirm_app_worker_quiesced`: confirms the combined production API/worker
   service has already been paused by an operator. The workflow does not pause
   or resume it. Since API and worker share one Railway service, pausing it
   interrupts both.
3. `accept_existing_backup_gap`: acknowledges the previously accepted
   backup gap. The only known backup is dated 2026-12-13 and PITR was disabled;
   this is not described as a fresh backup.

The protected GitHub `production` environment's required reviewers remain an
additional approval gate. Never weaken or bypass those protection rules.

## Runtime guard rails

The executor refuses to proceed unless:

- all three explicit gates are true;
- `ENVIRONMENT=production`;
- `DEPLOYMENT_REGION_ID=eu-west-1` and
  `DATABASE_REGION_ID=eu-west-1`;
- `TENANT_REGION_ROUTING_ENABLED=false`;
- the release SHA is a full lowercase 40-character commit;
- the database identity is exactly `railway / postgres / public`;
- the only Alembic revision is exactly
  `0029_single_worker_heartbeat`;
- an exclusive PostgreSQL advisory lock can be acquired;
- the existing read-only production preflight passes immediately before
  migration.

The executor calls Alembic with the exact target
`0045_public_demo_chat`. It does not use `head`, the existing generic
`migrate` process type, or any control-plane migration command.

Afterward it verifies the exact target revision and database identity,
`btree_gist`, zero tenants missing `default_region_id`, the key tables from
migrations 0040, 0041, 0043, and 0045, both outreach provider/lease columns,
and zero rows still in `sending`. It emits a sanitized JSON report and the exact marker
`PRODUCTION_MIGRATION=PASS` only after those checks succeed.

## Failure and recovery behavior

- No automatic retry, downgrade, restore, or service pause/resume.
- Any timeout, exception, unexpected revision, missing verification, or
  cleanup failure is a stop condition.
- A failed or interrupted attempt must be investigated using the observed
  Alembic revision and migration logs before any new attempt.
- Do not blindly rerun: a migration may have partially committed across
  revisions even if the overall command failed.
- Restore is a separate destructive decision and may discard writes made after
  the backup. It is never automated by this workflow.

## Still outside this PR

Merging this PR does not run the workflow or authorize a migration. Before a
real run, independently confirm the deployed release SHA, current production
revision, successful read-only preflight, operator-confirmed API/worker pause,
and the backup-gap acknowledgement. The operator must separately resume the
combined app/worker service after a verified migration. This PR does not
automate that operational sequence.
