# Production migration and Railway IaC preflight

This document separates repository validation, Railway infrastructure planning,
read-only database inspection, and any eventual production migration. Passing
one gate does not authorize the next.

## 1. Repository source-graph check

The **Production migration source graph preflight** workflow is a GitHub-hosted,
read-only source check. It checks out the exact release commit and verifies the
Alembic head and migration history. It does not connect to Railway or access a
database.

Run it manually with the exact 40-character commit SHA deployed to Railway
production. The currently reviewed release commit is
`468bd31b9fdec5a6aa6dd2380cc89aaa08a33896`.

The expected Alembic head is exactly
`0045_public_demo_chat (head)`, with a continuous history from
`0029_single_worker_heartbeat`.

## 2. Railway IaC plan workflow — plan only

The **Railway IaC plan (review only)** workflow evaluates
`.railway/railway.ts` against the Railway `deployment` environment. It first
runs the read-only `railway config partials list --json` command and uploads
that ownership map as a separate artifact. It uses
the official `railwayapp/config` GitHub Action with `command: plan` only.
The workflow deliberately omits the action's `environment` input: the pinned
Railway CLI version used here does not accept an `--environment` flag for
`railway config plan`. The Railway project token must therefore be scoped to
the intended `deployment` environment; the CLI plans against the token's
environment.

### GitHub setup

1. Create a GitHub Actions environment named `railway-iac-plan`.
2. Configure required reviewers on that environment before adding the secret.
3. Add `RAILWAY_TOKEN` as an environment secret. It must be a Railway
   project token scoped to the `LEADCLOSE.AI` project and the `deployment`
   environment. Do not use an account-wide `RAILWAY_API_TOKEN`.
4. Do not add `PRODUCTION_DATABASE_URL` or database credentials to this
   environment. This workflow does not connect to PostgreSQL.

The job runs only for same-repository pull requests (or a manual
`workflow_dispatch`). Fork pull requests are skipped. The token is supplied
only to the plan job after the GitHub environment's protection rules are met.

### Expected plan and review gate

The named IaC partial declares only
`agent-platform-production-preflight`, directly (without a conditional that
could silently produce an empty resource list). Review the ownership artifact
and confirm that no conflicting partial owns
`service.agent-platform-production-preflight`. The expected plan is:

- exactly one new service: `agent-platform-production-preflight`;
- no updates or deletions to the existing `agent-platform` service;
- no updates or deletions to `Postgres`, its persistent volume, domains, or
  other existing resources.

Inspect the downloadable plan artifact from the successful workflow run. The official action's default PR comment describes a merge-to-apply pattern, which this repository deliberately does not use, so automatic comments are disabled. If the plan
is empty, contains more than the one expected service addition, or proposes
any change to an existing resource, stop and investigate. Do not apply it.

### Deliberately absent

This workflow contains no apply job, no `railway config apply` command, and
no merge-triggered infrastructure mutation. Merging a pull request is not
authorization to apply Railway changes. A later apply, if ever needed, must
be a separate operation after the plan has been reviewed and explicit approval
has been obtained.

The Railway project token is capable of project-scoped Railway operations;
therefore the workflow must remain plan-only, protected by the
`railway-iac-plan` GitHub environment, and restricted to trusted
same-repository pull requests.

## 3. Isolated Railway database preflight service

After a separately approved Railway IaC apply creates the service, use the
dedicated one-shot service in the same Railway project and `deployment`
environment as PostgreSQL. Do not use the live combined API/worker service or
a GitHub-hosted runner for the database connection.

The service must build from `Dockerfile.preflight` and run only
`python -m app.runtime_entry preflight`. Its variables must use Railway
references, not copied secret values:

- `DATABASE_URL=${{Postgres.DATABASE_URL}}`
- `DATABASE_SSL_ROOT_CERT_B64=${{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}`
- `WORKSPACE_SESSION_DIGEST_KEY=${{agent-platform.WORKSPACE_SESSION_DIGEST_KEY}}`
- `ENVIRONMENT=production`
- `DEPLOYMENT_REGION_ID=eu-west-1`
- `DATABASE_REGION_ID=eu-west-1`
- `TENANT_REGION_ROUTING_ENABLED=false`

The service must have no public domain, volume, API process, worker process,
migration command, or restart loop. Run it once, inspect its logs, and require
`READ_ONLY_PREFLIGHT=PASS`. A pass is only a read-only data preflight; it is
not authorization to run migrations.

## 4. Production migration gates

Before any production migration:

1. Resolve the fresh-backup gap. The previously observed backup dated
   2026-12-13 is not a fresh pre-migration backup; point-in-time recovery was
   previously disabled.
2. Reconfirm the exact production Alembic revision and the release image.
3. Review the read-only preflight output and all failed or ambiguous checks.
4. Coordinate the combined API/worker service so no outreach worker can claim
   or process work during the migration. The API and worker share one Railway
   service, so pausing it interrupts both.
5. Review the outreach backlog and ambiguous provider outcomes.
6. Prepare the exact migration command, verification queries, and recovery
   decision points.

The migration must be a separate, explicitly authorized production operation.
Neither the source-graph check, the Railway IaC plan, nor
`READ_ONLY_PREFLIGHT=PASS` grants that authorization.
