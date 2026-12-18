# Railway Express readiness and disposable lifecycle rehearsal

## Purpose and authorization boundary

This document defines a **readiness investigation and a proposed disposable rehearsal only** for Agent Platform.

The current authorization covers a draft pull request and CI review. It does not authorize:
- enabling Railway Express or changing workspace/project settings;
- creating, forking, or deleting a Virtual Production Environment (VPE);
- creating services, databases, volumes, domains, sandboxes, or credentials;
- running deployment removal, rollback, stop, restart, deploy, or promotion operations;
- connecting a rehearsal to production databases, queues, volumes, or provider accounts;
- dispatching production workflows or applying database migrations.

Production remains untouched. Existing fail-closed guards for Railway deployment removal and rollback remain unchanged. This document does not re-enable or bypass them.

## Product distinctions to verify

Railway's December 17, 2026 Express announcement describes a Virtual Production Environment (VPE) as an agent's working fork of a production environment. Railway's Express product page describes a workflow that can fork, build, preview, observe, and later apply selected changes to production. The Express Release documentation says some features remain in beta / Priority Boarding.

Do not treat these terms as interchangeable:
- **VPE / Express working copy:** the proposed forked environment for agent-led full-stack work.
- **Railway Sandbox:** an isolated Linux VM for running commands. A Sandbox is not, by itself, a Railway service deployment and does not prove deployment-removal or rollback semantics.
- **Existing Railway environment:** a persistent project environment whose resources and settings may have operational consequences.

Before any VPE creation, confirm that VPE forking is enabled for this workspace, understand its exact fork semantics, and establish the available approval controls. Do not infer VPE behavior from Sandbox documentation.

Official references:
- [Railway Express announcement](https://blog.railway.com/p/railway-express-release)
- [Railway Express product page](https://railway.com/express)
- [Express Release documentation](https://docs.railway.com/platform/express-release)
- [Railway Public API documentation](https://docs.railway.com/integrations/api)
- [Railway Sandboxes documentation](https://docs.railway.com/sandboxes)

## Phase 0 — Readiness review (no resource creation)

Complete these checks using Railway's dashboard/docs or read-only APIs. Do not create a VPE or any other resource during this phase.

1. **Availability**
   - Confirm the Express agent experience and VPE/fork capability are enabled for this workspace.
   - Record whether the VPE capability is generally available, beta, or gated by Priority Boarding.
   - Identify whether the fork is created from the intended project/environment and whether its service selection can be restricted.

2. **Cost and lifecycle**
   - Review current workspace usage, billing period, agent usage, compute usage, and any available limits before any future approval.
   - Determine how a VPE is named, retained, paused, and destroyed; identify any persistent resources or snapshots that survive cleanup.
   - Estimate cost for the shortest possible rehearsal and define a hard stop/cleanup owner.

3. **Permissions and approval controls**
   - Determine the Railway Agent's effective permissions in a VPE and whether they are inherited from the initiating user or token.
   - Identify whether production apply/promotion is a distinct explicit action and whether it can be disabled or withheld for this task.
   - Confirm that no agent automation, PR automation, or staged-change acceptance can deploy to production without a separate human approval.
   - Do not grant an account-wide token to an agent for this exercise.

4. **Isolation**
   - Verify exactly what is copied versus newly provisioned: services, variables, secrets, databases, volumes, domains, private networking, queues, and scheduled jobs.
   - Verify whether copied variables retain references to production credentials or provider endpoints.
   - Require disposable database/queue state and test-only provider credentials or inert provider adapters.
   - Require explicit network egress restrictions where possible. If outbound calls cannot be constrained, ensure no production credentials or production provider endpoints are present.
   - Confirm that production traffic cannot be routed to or from the VPE.

5. **Evidence**
   - Record the exact source project/environment, VPE identifier, fork configuration, permission scope, cost estimate, and cleanup procedure only after a separately approved creation.
   - Store sanitized evidence; never include tokens, connection strings, secret values, personal data, or production payloads.

**Phase 0 exit condition:** a written readiness checklist establishes availability, cost, permissions, isolation, and cleanup. If any item is unknown, do not create the VPE.

## Phase 1 — Read-only Railway GraphQL schema inspection

The immediate objective is to establish the live API contract for deployment lifecycle operations. A trusted authenticated CLI environment is required; the existing Railway connector does not provide arbitrary GraphQL introspection or an authenticated CLI shell.

Run the following commands in order from a trusted workstation or approved Railway agent environment:

```bash
railway api schema
railway api search deployment
railway api describe deploymentRemove
railway api describe deploymentRollback
railway api describe Deployment
```

Capture the complete output and sanitize it before sharing. Do not share CLI configuration, authorization headers, API tokens, environment dumps, secret values, database URLs, or unrelated project variables.

The report must distinguish verified live schema facts from documentation-only descriptions and must record:
- exact argument names, types, nullability, and return types for `deploymentRemove` and `deploymentRollback`;
- the `Deployment` fields relevant to deployment status, removal, rollback eligibility, and active deployment identity;
- whether `deploymentStopped` exists and its exact type;
- whether instance identifiers and status fields are queryable and their exact types;
- any relevant enum values and deprecations;
- authorization errors or schema-access limitations, including sanitized error codes/messages.

A successful schema introspection does **not** prove operational behavior. No mutation is run during Phase 1.

### Authentication and least privilege

Railway documents account, workspace, and project token scopes. Prefer a dedicated project token scoped to the disposable rehearsal environment if it is sufficient for schema inspection and the later test operations. Do not use an account-wide token merely for convenience. Confirm the actual permissions and introspection behavior before relying on this choice.

Never place a token in a repository, issue, pull request, CI log, chat message, or committed command transcript. If authentication cannot be established without exposing a secret, stop and use Railway's supported secure login flow.

## Phase 2 — Disposable lifecycle rehearsal (separate approval required)

Proceed only after Phase 0 passes, Phase 1 has produced a reviewed schema report, and the user separately approves VPE creation and the exact rehearsal scope.

### Isolation requirements

- Use a clearly named disposable VPE / environment with a documented owner and expiry.
- Do not attach or mount the production Postgres volume.
- Do not use production database URLs, Redis/queue credentials, Twilio credentials, SendGrid credentials, signing keys, API keys, or customer data.
- Do not use live provider endpoints. Use inert adapters, test accounts, or a controlled mock endpoint.
- Disable inbound public domains unless the test requires one; if required, use a test-only domain and access controls.
- Inspect scheduled jobs, background workers, and queue consumers before starting services. They must not process production or shared queues.
- Confirm the VPE cannot receive production traffic and cannot promote changes to production.
- If any isolation property cannot be established, stop rather than testing against production.

### Test application

Prefer a minimal, dedicated lifecycle fixture over the full Agent Platform stack. The fixture should have:
- two distinguishable releases, A and B, with immutable commit/image identifiers;
- a test-only health endpoint;
- a controlled long-running request to observe shutdown/drain behavior;
- a SIGTERM handler that records signal receipt and graceful shutdown completion;
- an in-flight request counter and an explicit intake-pause/drain endpoint;
- no database or provider integration unless required for a separately defined test.

If Railway requires a full VPE fork to exercise the control plane, first inspect and neutralize all inherited credentials, endpoints, schedules, and traffic routes. Do not start the full Agent Platform services until that review is complete.

### Proposed test sequence

1. Record the VPE/environment identity and isolation configuration.
2. Deploy release A and verify its test-only health endpoint.
3. Deploy release B and verify its immutable release identity.
4. Start a controlled in-flight request against B.
5. Pause new test intake and wait for the in-flight counter to reach zero.
6. Record deployment and instance state before removal.
7. Invoke the reviewed removal operation against the exact B deployment only.
8. Poll and record deployment and instance state transitions, shutdown signal receipt, and completion/timeout behavior.
9. Confirm A's availability and the documented rollback eligibility state.
10. Invoke rollback against the exact eligible target only if the test plan explicitly authorizes that operation.
11. Verify the resulting deployment identity, status, health endpoint, and configuration.
12. Retain sanitized evidence, then destroy the VPE and verify cleanup.

The test must never guess a deployment ID or retry a lifecycle mutation after an ambiguous response. Stop on unexpected state, missing instance evidence, timeout, replacement deployment, or cleanup failure.

### Evidence to retain

- source and VPE environment identifiers;
- service, deployment, instance, release, and commit identifiers;
- timestamps for deployment transitions, SIGTERM receipt, drain completion, and health checks;
- before/after deployment and instance statuses;
- exact GraphQL operation names and sanitized response shapes;
- test request results and health-check results;
- rollback eligibility and resulting deployment identity;
- resource cleanup confirmation and cost observed.

Do not retain secrets, request bodies, recipient data, or production payloads.

## Phase 3 — Review and decision

Produce two separate outputs:

1. **Read-only schema inspection report:** live introspection evidence, exact contracts, limitations, and a clear separation between schema facts and observed behavior.
2. **Disposable lifecycle rehearsal report:** environment isolation, test evidence, actual lifecycle transitions, rollback behavior, cleanup, costs, and unresolved risks.

Any change to the production quiescence/removal or restoration/rollback guards must be a separate reviewed PR. This readiness/rehearsal PR must not alter those guards, production workflows, deployment settings, service configuration, secrets, or database state.

## Stop conditions

Stop immediately if:
- VPE access is not enabled or requires an unapproved billing/plan change;
- fork contents or inherited credentials cannot be established;
- production apply/promotion cannot be withheld;
- a production database, volume, queue, provider credential, or traffic route is present;
- the exact live API schema cannot be obtained;
- lifecycle semantics differ from the proposed test assumptions;
- a mutation returns an ambiguous result or state transitions cannot be verified;
- cleanup cannot be confirmed.

No fallback to production, no automatic promotion, no production mutation, and no infrastructure workaround is permitted under this plan.
