# Production recovery inventory: private-runner execution contract

## Scope and current status

The Railway Sandbox inventory workflow may be blocked before database access
when Railway refuses Sandbox provisioning. The alternative workflow
'.github/workflows/production-recovery-inventory-private-runner.yml' reuses
the existing read-only checker. It does not provision compute and remains
manually gated. No production inventory is authorized by this document.

## Required runner model: GitHub JIT, single-use

A trusted external provisioner must create a GitHub just-in-time (JIT)
self-hosted runner using GitHub's generate-JIT-config API and the encoded JIT
configuration. The runner must be configured for one job and must not be a
persistent runner installed on an API or worker production instance.

The workflow targets the dedicated runner group railway-private-recovery-jit.
That group must be restricted to this repository, contain only single-use JIT
runners, and permit registration only by the trusted provisioner. No ordinary
persistent self-hosted runner may be a member. Group membership and runner
registration permissions must be reviewed before any workflow is enabled.

Required controls:

- Use a narrowly scoped GitHub App installation token, not a long-lived PAT.
  Grant only the repository permissions needed to create a JIT runner and
  observe its lifecycle. Keep the App private key and installation token in
  the provisioner's secret store, never on the runner.
- Generate a unique runner name and labels: self-hosted, linux, x64, and
  railway-private-recovery.
- Start the runner with the one-time JIT configuration. Do not register a
  reusable runner with config.sh or retain a runner registration token.
- Place the runner process in an authorized Railway private-network context
  that can resolve and reach the test PostgreSQL service through its
  .railway.internal hostname. Do not attach it to the production API or
  worker process.
- Do not expose inbound ports, a public domain, a public database endpoint,
  or a TCP proxy. Restrict outbound access to what GitHub Actions and the
  approved test require.
- Destroy the runner host after the job. A GitHub runner label or environment
  variable is not evidence of ephemerality.

GitHub JIT registration is a one-job runner mechanism; it does not itself
create or destroy the compute host. The provisioner remains responsible for
host lifecycle and must produce independently reviewable evidence.

## Required teardown and credential-revocation evidence

For every runner execution, retain a sanitized audit record containing:

1. JIT runner creation request timestamp, unique runner name, returned runner
   ID, runner group, labels, and confirmation that JIT configuration was used.
2. The GitHub Actions workflow run ID and job ID assigned to that runner.
3. Job completion timestamp and terminal conclusion.
4. A post-job GitHub API query showing the runner ID is no longer registered.
5. Host/provider evidence showing the runner process and host were destroyed.
6. Confirmation that the one-time JIT configuration was discarded and the
   GitHub App installation token was revoked or allowed to expire; the App
   private key was never present on the runner.
7. Confirmation that no reusable runner credential, disk snapshot, or
   runner workspace containing credentials was retained.

If the job is canceled, times out, or loses connectivity, the provisioner
must still destroy the host, revoke/expire its short-lived credentials, and
verify runner deregistration. A failed teardown is a security incident and
blocks further use.

## Private-network feasibility test — non-production only

Before any production workflow dispatch, run the separately gated
private-recovery-network-probe.yml workflow on the same JIT runner runtime,
using only a disposable non-production PostgreSQL service in the same
authorized Railway private-network context. The test must demonstrate:

- DNS resolution of the test service's .railway.internal hostname to
  non-public addresses;
- TCP connection to the test PostgreSQL port;
- PostgreSQL TLS negotiation with sslmode=verify-full, the supplied test
  CA, and hostname verification;
- a harmless SELECT 1 against the disposable test database.

The probe must not receive production DB credentials, production CA
secrets, or production environment access. A GitHub-hosted runner is not
evidence of Railway private-network reachability. Capture sanitized hostname,
resolved IPs, TCP result, TLS result, runner name/ID, workflow run/job IDs,
and teardown evidence. Never print DSNs, passwords, certificates, or tokens.

## Production inventory workflow boundary

The production inventory workflow remains manually dispatched with a
false-by-default authorization input and a protected production environment.
It uses a separate least-privilege database credential with SELECT access only.
The existing checker enforces sslmode=verify-full, CA verification, a
PostgreSQL READ ONLY transaction, statement timeout, SELECT-only inventory
queries, and rollback.

The production deployment SHA is operator-supplied provenance; it is not
independently verified by this workflow. No migration, deployment, restart,
queue mutation, retry, message mutation, provider call, or automatic recovery
action is included.

## Activation gates

Do not dispatch production inventory until all are independently evidenced:

1. The runner group is dedicated, repository-restricted, and contains only
   one-job JIT runners registered by the trusted provisioner.
2. The runner uses GitHub JIT configuration and accepts only one job.
3. The actual runner host is ephemeral and its destruction is proven.
4. GitHub runner deregistration and short-lived credential revocation/expiry
   are proven after the job.
5. The isolated non-production probe passes private DNS, TCP, PostgreSQL TLS
   hostname verification, and SELECT 1.
6. The production DB credential is least-privilege and read-only at the role
   level as well as within the transaction.
7. GitHub production environment approval and required reviewers are active.
8. The worker identity, region, and operator-supplied deployment SHA are
   checked against current authoritative deployment metadata.
9. A reviewer has inspected the exact workflow commit and all CI results.

If any item cannot be demonstrated, keep both inventory workflows dormant.
Production recovery remains unverified.
