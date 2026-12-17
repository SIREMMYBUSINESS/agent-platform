# Railway production preflight configuration

This named IaC partial owns only the
`agent-platform-production-preflight` service. The GitHub Actions
`railway-iac-plan` environment supplies a project token scoped to the
Railway `deployment` environment; the configuration therefore declares
the preflight resource directly rather than conditionally omitting it based on
a context string. The partial does not declare or manage the live
`agent-platform` API/worker service, PostgreSQL, volumes, domains, or
production application variables.

The service source is this repository's `main` branch. Its build is
explicitly pinned to the root-context `Dockerfile.preflight`, and its
only start command is `python -m app.runtime_entry preflight`. The
restart policy is `NEVER`.

## Review and apply

From a checkout of this repository, install the IaC authoring dependency and
use Railway CLI 5.45.1 or newer:

```sh
npm install --prefix .railway
railway config plan
```

The plan workflow first runs the read-only `railway config partials list --json`
command and stores the ownership report as a separate artifact. Review that
report before interpreting the plan. The plan for the `deployment`
environment must show exactly one service addition named
`agent-platform-production-preflight`, with no updates or deletions to
any existing service, database, volume, variable, or domain. In every other
environment, do not apply this configuration.

Do not apply a plan that contains any other changes. Applying this partial is
a separate infrastructure action and must be explicitly approved. The IaC
file injects only Railway variable references to the existing Postgres and
`agent-platform` service variables; no secret values are stored in source.

The preflight remains read-only. It is not a migration runner.
