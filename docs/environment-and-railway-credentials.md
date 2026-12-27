# Environment and Railway credential boundaries

This repository has separate staging and production providers. Do not infer a
Railway staging environment from the existence of application staging.

| Component | Environment | Provider |
| --- | --- | --- |
| Application backend | Staging | Render |
| Staging database | Staging | Neon |
| API and worker | Production | Railway |
| Production database | Production | Railway Postgres |

The Railway credential verification workflow is intentionally production-scoped
because Railway hosts production in this architecture. It performs only:

- a local contract check for the workspace-scoped `RAILWAY_API_TOKEN` mapping;
- Railway CLI partial-ownership inspection against the known production project
  and environment, without changing service configuration;
- a presence check for the separate `RAILWAY_PROJECT_TOKEN`; and
- a plan-only IaC action when that project token is configured.

It does not create Railway environments or Sandboxes, start/stop/remove
deployments, alter service variables, deploy code, or run database migrations.
It does not access Neon or Render staging. Staging credential checks and
application smoke tests belong in the Render/Neon staging workflows and must
use their own staging-only credentials and database branch.

Credential conventions:

- `RAILWAY_API_TOKEN`: workspace/account-scoped token used by Railway CLI and
  Sandbox SDK consumers that require workspace access.
- `RAILWAY_TOKEN`: retained as the GitHub secret name for the GraphQL
  production deployment controller; it is mapped to `RAILWAY_API_TOKEN`
  only in CLI/Sandbox steps that use the workspace token convention.
- `RAILWAY_PROJECT_TOKEN`: distinct project-scoped token used by
  `railwayapp/config@v1` for IaC plan. Its absence skips that plan; it is not
  interchangeable with the workspace token.

A successful read-only check proves only the specific consumer and operation
that ran. It does not prove every token consumer is correctly configured and
does not authorize production stop, deployment removal, or migration.
