# Approval-gated production migration executor

This workflow prepares a one-shot migration path without creating a permanent
Railway service. Passing the source-graph or read-only preflight does not
authorize a migration.

## Execution architecture

- GitHub Actions manual dispatch only; no push, merge, schedule, or deploy
  trigger.
- The workflow checks out the exact 40-character production release SHA and
  validates its Alembic graph has exactly one head:
  `0045_public_demo_chat`, continuous from
  `0029_single_worker_heartbeat`.
- A separate protected `production` environment approval is required before
  any production operation.
- The workflow requires the exact active Railway deployment ID and expected
  release SHA. It queries the project, environment, and service-scoped active
  deployment list and refuses to stop a different deployment or a deployment
  whose commit metadata does not match.
- It removes only that exact active app deployment, then polls the deployment
  record until Railway reports `status=REMOVED`,
  `deploymentStopped=true`, and every returned instance has
  `status=STOPPED`. It also verifies no successful deployment remains active.
  A checkbox is not used as evidence of quiescence.
- Only after the stop-and-verify gate passes does the workflow create a private,
  ephemeral Railway Sandbox for the migration.
- Railway resolves the Postgres URL, PostgreSQL CA, and workspace digest key
  inside the Sandbox; secrets are not passed to the GitHub runner.
- The deployed release's application code and migrations are transferred from
  the exact requested SHA. The reviewed executor script comes from the
  workflow branch under review.
- The Sandbox is destroyed in a `finally` cleanup path. A cleanup failure is
  a hard failure and must be investigated before another attempt.
- No permanent Railway service, volume, domain, or production service
  configuration is created or changed. Postgres is not stopped.

## Required manual gates

All boolean authorization/precondition inputs default to false; the deployment ID defaults to empty.

1. `production_deployment_id`: the exact current active Railway deployment ID.
   It must be checked against live Railway state immediately before dispatch.
2. `confirm_upstream_work_drained`: operator confirmation that the maintenance
   window is active, upstream submissions are paused, and active provider/queue
   work has been drained. This is an operational precondition, not proof that
   Railway has stopped the deployment.
3. `authorize_app_worker_stop`: explicit authorization to remove the exact
   combined production API/worker deployment after ID and commit verification.
4. `authorize_production_migration`: explicit authorization for the one-shot
   production migration, which runs only after quiescence is independently
   verified.
5. `accept_existing_backup_gap`: acknowledges the previously accepted
   backup gap. The only known backup is dated 2026-12-13 and PITR was disabled;
   this is not described as a fresh backup.

The protected GitHub `production` environment's required reviewers remain an
additional approval gate. Never weaken or bypass those protection rules.

## Runtime guard rails

The quiescence gate fails closed unless:
- the deployment ID is the latest successful deployment in the exact
  project/environment/service;
- the deployment's commit metadata matches the full expected release SHA;
- Railway confirms removal, `deploymentStopped=true`, and every instance is
  `STOPPED`; and
- no successful deployment remains active.

The migration executor additionally refuses to proceed unless:
- `ENVIRONMENT=production`;
- `DEPLOYMENT_REGION_ID=eu-west-1` and
  `DATABASE_REGION_ID=eu-west-1`;
- `TENANT_REGION_ROUTING_ENABLED=false`;
- the release SHA is a full lowercase 40-character commit;
- the database identity is exactly `railway / postgres / public`;
- the only Alembic revision is exactly
  `0029_single_worker_heartbeat`;
- an exclusive PostgreSQL advisory lock can be acquired; and
- the existing read-only production preflight passes immediately before
  migration.

The executor calls Alembic with the exact target
`0045_public_demo_chat`. It does not use `head`, the existing generic
`migrate` process type, or any control-plane migration command.

Afterward it verifies the exact target revision and database identity,
`btree_gist`, zero tenants missing `default_region_id`, the key tables from
migrations 0040, 0041, 0043, and 0045, both outreach provider/lease columns,
and zero rows still in `sending`. It emits a sanitized JSON report and the
exact marker `PRODUCTION_MIGRATION=PASS` only after those checks succeed.

## Controlled restoration

Restoration is a separate manually dispatched workflow protected by the same
GitHub `production` environment. It requires:
- the exact deployment ID recorded before quiescence;
- the exact full release SHA recorded for that deployment;
- an explicit `authorize_production_restoration=true` dispatch input;
- Railway to report that the exact removed deployment is rollback-eligible
  (`canRollback=true`); and
- Railway's rollback operation to return a deployment that reaches
  `SUCCESS`, followed by successful production `/health`, `/ready`, and
  `/health/components` checks. The component probe must report database and
  worker healthy.

The workflow does not guess a deployment, rebuild from a branch, or fall back
to a different release. Railway's rollback eligibility depends on its
deployment retention policy. If `canRollback` is false, the workflow stops;
an operator must use Railway's supported recovery controls after separately
reviewing the available deployment/image retention. No automatic redeploy or
database restore is attempted.

## Failure and recovery behavior

- No automatic retry, downgrade, database restore, or app/worker restart.
- Any timeout, exception, unexpected deployment ID/SHA, replacement
  deployment, missing stopped-instance evidence, unexpected Alembic revision,
  or cleanup failure is a stop condition.
- A failed or interrupted migration must be investigated using the observed
  Alembic revision and migration logs before any new attempt.
- Do not blindly rerun: a migration may have partially committed across
  revisions even if the overall command failed.
- Database backup restoration is a separate destructive decision and may
  discard writes made after the backup. It is never automated here.

## CI coverage

The source-graph job runs Node's built-in test runner against mocked Railway
GraphQL responses. Tests cover exact deployment ID and SHA matching,
successful removal and stopped-instance verification, fail-closed behavior
when an unexpected deployment is active, fail-closed SHA mismatch, a running
instance timeout, rollback eligibility, and post-rollback health verification.
CI tests do not call Railway and do not mutate production.

## Still outside this PR

Merging this PR does not run any workflow or authorize a production operation.
Before a future dispatch, independently verify the live deployment ID and SHA,
the current database revision, and the successful read-only preflight. Schedule
a maintenance window, pause upstream work submissions, and drain active
provider/queue work before authorizing the combined API/worker deployment
removal. The application and worker share one deployment, and this gate does
not claim that SIGTERM will drain work safely; Railway's configured draining
window must not be treated as a substitute for that pre-stop operational step. After a verified migration, separately
dispatch the restoration workflow with the recorded deployment ID and SHA.
