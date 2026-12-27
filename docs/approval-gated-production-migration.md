# Approval-gated production migration executor

This workflow prepares a one-shot migration path without creating a permanent
Railway service. Passing the source-graph or read-only preflight does not
authorize a migration.

## Execution architecture

- GitHub Actions manual dispatch only; no push, merge, schedule, or deploy
  trigger.
- The workflow checks out the exact 40-character production release SHA and
  validates its Alembic graph has exactly one head:
  `0046_redundant_index_cleanup`, continuous from
  `0029_single_worker_heartbeat`.
- A separate protected `production` environment approval is required before
  any production operation.
- The workflow requires the exact active Railway deployment ID and expected
  release SHA. It queries the project, environment, and service-scoped active
  deployment list and refuses to stop a different deployment or a deployment
  whose commit metadata does not match.
- The stop controller targets only the exact combined API/worker deployment
  after checking its service-scoped active deployment ID, status, release SHA,
  and `canRollback=true`. It requires explicit dispatch attestations that
  upstream producers and in-flight provider work are drained and that stopping
  the combined service (including API downtime) is authorized. It then calls
  Railway's documented `deploymentRemove(id)` mutation exactly once and polls
  the same deployment until `status=REMOVED`, `deploymentStopped=true`, and
  every returned instance is `STOPPED`. Empty instance lists, partial stops,
  timeouts, and unexpected states fail closed. The pre-stop rollback eligibility
  check prevents taking the API offline when Railway says the exact deployment
  cannot be rolled back. Railway's public docs describe Remove as stopping the
  running deployment and marking it `REMOVED`; the public API schema is
  introspectable. See the Railway [Public API](https://docs.railway.com/integrations/api),
  [Manage Deployments](https://docs.railway.com/integrations/api/manage-deployments),
  and [Deployment reference](https://docs.railway.com/deployments/reference).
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
2. `confirm_upstream_work_drained`: operator attestation that the maintenance
   window is active, upstream submissions are paused, and active provider/queue
   work has been drained. This is not machine-verified evidence. A separate
   measurable drain protocol is still required before deployment removal can
   be enabled.
3. `authorize_app_worker_stop`: explicit authorization to remove the exact
   combined production API/worker deployment after ID, commit, and rollback-
   eligibility verification. This includes planned API downtime.
4. `authorize_production_migration`: explicit authorization for the one-shot
   production migration, which runs only after quiescence is independently
   verified.
5. The operator has explicitly accepted proceeding without independent
   restore-test evidence. The only known backup is dated 2026-12-13 and PITR
   was disabled; this is not a fresh or restore-verified backup.

The protected GitHub `production` environment's required reviewers remain an
additional approval gate. Never weaken or bypass those protection rules.

## Runtime guard rails

The stop controller now implements Railway's documented deployment-removal
mutation and polls the documented deployment/instance state fields. This code
is covered by mocked contract tests, not a live production mutation. The
workflow's migration job remains hard-disabled until the measured upstream
producer/provider drain procedure, backup-recovery gate, and restoration path
are independently proven. A dispatch attestation alone is not sufficient to
remove that workflow-level block.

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
`0046_redundant_index_cleanup`. It does not use `head`, the existing generic
`migrate` process type, or any control-plane migration command.

Afterward it verifies the exact target revision and database identity,
`btree_gist`, zero tenants missing `default_region_id`, the key tables from
migrations 0040, 0041, 0043, 0045, and 0046, both outreach provider/lease columns,
and zero rows still in `sending`. It emits a sanitized JSON report and the
exact marker `PRODUCTION_MIGRATION=PASS` only after those checks succeed.

## Controlled restoration

Restoration is a separate manually dispatched workflow protected by the same
GitHub `production` environment. Its rollback mutation is currently hard-
disabled pending independent validation of Railway rollback mutation semantics
and live recovery behavior. When re-enabled, it must require:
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
CI tests do not call Railway and do not mutate production. They verify that
missing drain/stop attestations, an unexpected active deployment ID, a commit
mismatch, missing rollback eligibility, an incomplete instance stop, or an
empty instance list prevents the stop from being accepted. Live production
operations remain separately protected and are not exercised by CI.

## Still outside this PR

Merging this PR does not run any workflow or authorize a production operation.
Before enabling the production migration job, establish observable
provider/queue drain evidence, prove the exact deployment restoration path in a
non-production environment or an explicitly approved isolated test, and
resolve the backup-recovery gate. The current workflow remains hard-disabled
until those separate prerequisites are satisfied. Also supply the exact
live deployment SHA explicitly: the migration workflow intentionally has no
stale default. The application and worker share one deployment; SIGTERM and a
configured draining window are not accepted as proof that in-flight work has
finished.


## Combined-service downtime stop control

The current production topology runs API and worker in one Railway deployment.
The approved maintenance path therefore removes that exact deployment and
accepts API downtime; it does not pretend that a separate worker replica exists.
Before the mutation, the guard requires both explicit operator attestations
(`CONFIRM_UPSTREAM_WORK_DRAINED=true` and
`AUTHORIZE_APP_WORKER_STOP=true`) and a rollback-eligible exact deployment.
After the mutation, only Railway's terminal deployment state plus per-instance
STOPPED status constitutes control-plane stop evidence. SQL heartbeat and
outreach snapshots remain an independent second gate.

The executor must not infer that queued jobs or provider requests drained merely
because the API/worker container stopped. The upstream drain attestation is a
separate operational prerequisite. A successful stop does not itself authorize
migration: the production producer pause, read-only quiescence checker, backup
recovery gate, exact Alembic graph, database identity, and protected environment
approval must all pass before DDL.

Railway's deployment removal API is not a graceful worker-only pause. It stops
the whole combined deployment, so API downtime is expected. Do not run this
control while a user-facing maintenance window has not been announced.
