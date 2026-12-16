# Railway production preflight configuration

This IaC partial owns only `agent-platform-production-preflight` in the
Railway environment named `deployment`. It does not declare or manage the
live `agent-platform` API/worker service, PostgreSQL, volumes, domains, or
production application variables.

The service source is this repository's `main` branch. Its build is explicitly
pinned to the root-context `Dockerfile.preflight`, and its only start command
is `python -m app.runtime_entry preflight`. The restart policy is `NEVER`.

## Review and apply

From a checkout of this repository, install the IaC authoring dependency and
use Railway CLI 5.42.1 or newer:

```sh
npm install --prefix .railway
railway config plan
```

Before any apply, inspect the plan. In the `deployment` environment it must
show exactly one service addition named
`agent-platform-production-preflight`, with no updates or deletions to any
existing service, database, volume, variable, or domain. In every other
environment this partial declares no resources.

Do not apply a plan that contains any other changes. Applying this partial is
a separate infrastructure action and must be explicitly approved. After the
service exists, configure its database URL, CA certificate, and session-key
references through Railway variables; do not place secret values in this
repository.

The preflight remains read-only. It is not a migration runner.
