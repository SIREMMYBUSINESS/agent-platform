# Private recovery JIT host provisioner

## Purpose and boundary

\`scripts/private_recovery_jit_provisioner.py\` provisions one GitHub JIT
runner for an already-queued, manually dispatched private-recovery workflow.
It does not dispatch workflows, create cloud infrastructure itself, access
Railway databases, or perform production operations.

A trusted external host adapter is required because the actual compute and
Railway private-network attachment provider is not configured in this
repository. The adapter is an executable supplied by that host environment.

## GitHub account prerequisite

Runner groups are an organization/enterprise feature. The current repository owner, `SIREMMYBUSINESS`, is a personal GitHub account, so the existing `railway-private-recovery-jit` organization-group design cannot be activated against the repository in its current location. Before provisioning, the repository must be transferred to a GitHub organization that can create a dedicated selected-repository, selected-workflow runner group. Do not replace this boundary with a personal-repository runner that is available to arbitrary workflows in this public repository. This PR does not create an organization or transfer the repository.

## Invocation contract

The provisioner requires:

- \`GITHUB_REPOSITORY\`: \`owner/repository\`.
- \`GITHUB_APP_INSTALLATION_TOKEN\`: short-lived installation token from a
  trusted secret store; never a PAT and never stored on the runner host.
- \`GITHUB_RUNNER_GROUP_ID\`: numeric ID of \`railway-private-recovery-jit\`.
- \`EXPECTED_WORKFLOW_RUN_ID\` and \`EXPECTED_WORKFLOW_JOB_ID\`: exact queued
  run/job the external controller is servicing.
- \`PRIVATE_RUNNER_HOST_ADAPTER\`: absolute executable path to the host adapter.
- Optional positive integer timeouts:
  \`RUNNER_ONLINE_TIMEOUT_SECONDS\`,
  \`RUNNER_JOB_TIMEOUT_SECONDS\`,
  \`RUNNER_CLEANUP_TIMEOUT_SECONDS\`, and
  \`RUNNER_POLL_INTERVAL_SECONDS\`.

The GitHub App installation token must be short-lived and scoped to the target organization/repository. Grant organization `Self-hosted runners: write`, repository `Actions: read`, and `Metadata: read` as needed for the group and job checks. The JIT API requires runner-management write permission. Do not grant workflow dispatch or repository contents write. The provisioner does not create or dispatch workflow runs.

## Preflight checks

Before creating a runner, the controller verifies that:

1. The runner group is named \`railway-private-recovery-jit\`.
2. Group visibility is selected-repository only, its public-repository
   setting matches the repository visibility, and workflow restrictions are enabled.
3. The selected repository list contains exactly this repository.
4. The group workflow allowlist contains exactly the two approved private-recovery
   workflows, pinned to `refs/heads/main`.
5. The exact target run is a \`workflow_dispatch\` run from one of those
   workflows.
6. The exact target job is queued, unassigned, and requests all four required
   runner labels.

It then asks GitHub to generate a one-job JIT configuration for that group.

## Host adapter protocol

The controller invokes the adapter as \`ADAPTER provision\` and
\`ADAPTER destroy\`. JSON is sent on standard input; JIT configuration is
never placed in command-line arguments or printed by the controller.

Provision input includes a unique runner name, runner ID, group, labels,
repository, workflow path, one-time encoded JIT configuration,
\`one_job_only: true\`, and the required network context
\`authorized-railway-private-network\`.

If the provision command fails after partially creating a host but before it can return a host ID, the adapter itself must roll back that partial host before exiting nonzero. The provision command must create an ephemeral host in the authorized
Railway private-network context, start the runner using the supplied JIT
configuration, and return JSON containing a non-empty \`host_id\`. It must not
create a public endpoint, inbound listener, TCP proxy, or persistent runner.

After the exact job completes, the controller waits for GitHub to deregister
the JIT runner and calls \`ADAPTER destroy\` with the host ID. The destroy
command must return JSON containing \`{"destroyed": true}\`. On timeout or
failure, the controller still attempts GitHub runner removal and host
destruction. Failed teardown blocks the run.

The adapter must be independently tested and must provide auditable host
creation, network attachment, destruction, and credential-disposal evidence.
A returned \`host_id\` is not proof of network isolation or destruction.

## Security and operational constraints

- Never put the installation token, private key, or encoded JIT configuration
  in logs, artifacts, command-line arguments, or runner environment beyond
  what the runner bootstrap requires.
- Adapter stdout/stderr and GitHub error bodies are not forwarded to logs.
- The JIT runner is single-job and must be removed after that job.
- The separate non-production network probe must pass DNS, TCP,
  PostgreSQL TLS \`verify-full\`, and \`SELECT 1\` before production inventory
  is considered executable.
- The production inventory remains manually dispatched, explicitly
  authorized, environment-protected, and read-only.
- No production workflow is dispatched by this provisioner or its CI tests.
- No production migration, deployment, restart, queue mutation, retry, or
  provider action is performed.

## Current readiness

This PR supplies the provider-neutral GitHub JIT controller, adapter protocol,
and runner-independent tests. It does not supply a live host adapter, create a
host, prove private-network connectivity, or establish runner capacity.
Production recovery inventory remains unverified until those steps are
completed and separately authorized.
