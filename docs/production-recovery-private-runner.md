# Production recovery inventory: private-runner execution contract

## Why this exists

The Railway Sandbox inventory workflow can complete its disposable PostgreSQL
tests but may be blocked before database access when Railway refuses Sandbox
provisioning. The alternative workflow in
`.github/workflows/production-recovery-inventory-private-runner.yml` reuses
the existing `scripts/production_recovery_preflight.py` checker. It does not
replace or weaken that checker.

## Required execution environment

The workflow intentionally does not provision compute. Before it can run, an
operator/platform administrator must provide a **short-lived, ephemeral
GitHub self-hosted runner** that:

- runs inside a Railway runtime/network context that can resolve and reach the
  production PostgreSQL service through its `.railway.internal` hostname;
- is registered with the exact labels
  `self-hosted`, `linux`, `x64`, `railway-private-recovery`, and
  `ephemeral`;
- is genuinely ephemeral (one job, then destroyed), not a persistent runner
  installed on an API or worker production instance;
- has outbound connectivity needed for GitHub Actions registration and job
  execution, but no public inbound endpoint;
- is not an application service and does not expose a public domain.

The runner must be provisioned outside this workflow. The workflow does not
create a Railway service, VM, tunnel, public TCP proxy, or network route. A
runner label is only a scheduling selector; it is not proof of ephemeral
lifecycle. The environment variable `RECOVERY_RUNNER_EPHEMERAL=true` is an
operator attestation and must only be configured by the trusted runner
provisioning system after enforcing one-job destruction.

**Important feasibility gate:** Railway private networking is scoped to
Railway workloads. A generic GitHub-hosted runner or an unrelated cloud
runner cannot be assumed to reach a `.railway.internal` hostname. If an
ephemeral runner cannot be placed in an authorized Railway network context
without creating a persistent production service, this workflow must remain
unusable. Do not substitute a public database endpoint, public TCP proxy,
long-lived runner, production API/worker shell, or weakened TLS settings.

## GitHub environment configuration

Configure these values only in the protected `production` environment:

| Name | Type | Purpose |
| --- | --- | --- |
| `PRODUCTION_RECOVERY_DATABASE_URL` | Secret | Read-only database connection string using the Railway private hostname |
| `DATABASE_SSL_ROOT_CERT_B64` | Secret | Base64-encoded trusted PostgreSQL CA certificate |
| `PRODUCTION_EXPECTED_WORKER_ID` | Variable | Exact worker service identity expected in heartbeat rows |
| `PRODUCTION_EXPECTED_DATABASE_REGION_ID` | Variable | Expected database region, if used by the checker |
| `RECOVERY_RUNNER_EPHEMERAL` | Variable | Must be `true`, set only by trusted ephemeral runner provisioning |

The database credential must be a dedicated least-privilege role with SELECT
access to the inventory's required catalog and application tables. Do not use
a general application owner credential. Keep GitHub environment approval
enabled. Do not place secrets in repository variables, command-line
arguments, logs, artifacts, or workflow summaries.

## Execution guarantees and limitations

The launcher rejects execution unless the ephemeral attestation is present,
the DSN hostname ends in `.railway.internal`, the CA secret exists, the
expected worker identity is configured, and the supplied source SHA is
well-formed. The existing checker then independently validates the CA,
connects with `sslmode=verify-full`, starts `SET TRANSACTION READ ONLY`,
sets a statement timeout, runs SELECT-only inventory queries, rolls back,
and emits the existing structured aggregate report.

The source SHA remains operator-supplied provenance; this workflow does not
independently verify the deployed Railway image/source. The runner marker is
also an attestation, not cryptographic proof. These facts must remain visible
in the execution summary.

No migration, deployment, restart, queue mutation, retry, message mutation,
provider call, or automatic recovery action is part of this workflow.

## Pre-activation checklist

Do not dispatch the production inventory until all items are independently
confirmed:

1. The runner is truly one-job ephemeral and destroyed after the job.
2. The runner has private DNS and TCP reachability to the production DB using
   the private Railway hostname.
3. TLS hostname verification succeeds with the supplied CA; never use
   `sslmode=require`, `prefer`, or `disable`.
4. The database credential is least-privilege and read-only at the role level
   as well as within the transaction.
5. GitHub `production` environment approval and required reviewers are active.
6. The worker identity, region, and operator-supplied deployment SHA are
   checked against current authoritative deployment metadata.
7. A reviewer has inspected the exact workflow commit and its safety tests.

If any item cannot be demonstrated, keep the existing Railway Sandbox workflow
and this alternative dormant. Production recovery remains unverified.
