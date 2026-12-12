# Agent Platform Skeleton

This project is the Phase 0 foundation for a receptionist and outreach agent platform.

It includes:

- Tenant and conversation models
- Workflow state machine
- Policy checker
- Event bus
- Inbound API
- Receptionist agent

## Local setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[test]"
```

On Windows, activate the environment with `.venv\Scripts\Activate.ps1`.

Copy `.env.example` to `.env` to customize local settings. Settings are validated when loaded; `.env.<ENVIRONMENT>` overrides `.env`, and process environment variables override both. For example, use `.env.production` for production-specific values. Production deployments must mount database and Redis URLs as protected secret files and set `DATABASE_URL_FILE` and `REDIS_URL_FILE`; production database connections require certificate-verified TLS. See the [production operations runbook](ops/runbooks/production-operations.md). API startup does not connect to PostgreSQL or Redis.

## Run locally

```bash
python -m uvicorn app.main:app --reload
```

The health endpoint is `GET http://127.0.0.1:8000/health`.


## Ambiguous outbound delivery and reconciliation

The outreach service commits a per-attempt call-start marker immediately before the provider HTTP/SMTP send operation. The marker is fenced by the current attempt number. A failure before that marker is a definite pre-send failure; a timeout, connection reset after request start, or 5xx response is ambiguous and transitions the message to `outcome_unknown`. A 429 is retried only after its bounded `Retry-After` delay. Other 4xx responses are not automatically retried.

Each attempt records only identifiers and delivery metadata (attempt number, call-start/finish timestamps, outcome, provider message ID, HTTP status, error code, and retry delay); message bodies and recipient addresses are not copied into the attempt ledger. The additive regional migration is `0043_outreach_provider_outcomes`. Existing `sending` rows are conservatively backfilled as `outcome_unknown`; the migration does not resend them.

Twilio status callbacks reconcile SMS/WhatsApp outcomes when `status_callback_base_url` and the account auth token are configured. SendGrid Event Webhook callbacks use the configured `email_webhook_public_key` and the `message_id`/attempt metadata in `custom_args`. The tenant-scoped operator queue is available through `GET /campaigns/messages/outcome-unknown` to a principal with the `outreach_reconciler` role; it returns delivery metadata only, not message bodies. If no callback is available, an operator with both `campaign_writer` and `outreach_reconciler` roles may call `POST /campaigns/messages/{message_id}/reconcile-not-sent` with `{"confirm_not_sent": true}`. This is an explicit attestation, is audited, rechecks current consent/suppression, and queues a fresh attempt. Never use it merely because a provider response is delayed.

The worker uses a 60-second delivery lease against the adapters' 10-second default provider timeout. A fenced call-start write refreshes the lease immediately before the provider request. The worker scheduler scans expired leases every five seconds: an expired attempt with no call-start marker is safe to reschedule; an attempt with the marker becomes `outcome_unknown` and is never automatically resent. A stale worker cannot cross the provider boundary after its lease has expired. The lease migration is `0044_outreach_delivery_leases`.

The Prometheus gauge `outreach_outcome_unknown_messages` reports the durable unresolved count. The `OutreachOutcomeUnknown` alert fires while the backlog remains nonzero for five minutes. No migration runs automatically at application startup; apply the regional migration through the approved deployment process only.

## Database schema

**Regional migration head:** `0044_outreach_delivery_leases` (44 revisions). The control database uses a separate migration chain in `control_migrations`. For every new environment and deployment, run `python -m alembic -c alembic.ini upgrade head`. The phase-specific revision references below describe historical minimum schema levels only; they are not deployment targets.

Production schema changes are managed with Alembic. Supply `DATABASE_URL` locally, or mount its protected secret file and set `DATABASE_URL_FILE` in production, then run migrations explicitly before starting inbound traffic:

```bash
python -m alembic -c alembic.ini upgrade head
```

The API does not create tables or run migrations during startup. Alembic revisions create tenant, business, contact, conversation, message, appointment, workflow history, and event log tables with tenant-scoped foreign keys. The `/inbound` endpoint resolves its tenant from a verified API key. That tenant,
business, and contact must be provisioned before requests can be persisted.
The request body's `tenant_id` is a compatibility assertion checked against
`principal.tenant_id`; it never selects the authorized tenant.

Provision the authenticated tenant, its business, and contacts through a trusted
administrative or deployment path before accepting inbound traffic. Inbound
requests only resolve existing records; missing records return 404 and are
never created from request data. Contact-to-business association is checked
within the configured tenant.

For a manual initial provision, run an audited SQL transaction through a
trusted database administration path, then provision an API key for that tenant:

```sql
BEGIN;
INSERT INTO tenants (id, name, region, default_timezone)
VALUES ('<tenant-id>', '<tenant-name>', 'US', 'UTC');
INSERT INTO businesses (id, tenant_id, name, vertical, region, default_language)
VALUES ('<business-id>', '<tenant-id>', '<business-name>', 'general', 'US', 'en');
INSERT INTO contacts (id, tenant_id, business_id, full_name, consent_status)
VALUES ('<contact-id>', '<tenant-id>', '<business-id>', '<contact-name>', 'unknown');
COMMIT;
```

Do not expose this provisioning transaction through the public inbound endpoint.
Use established IDs; `tenant_id` must match the authenticated principal.

### Session and transaction ownership

- The persistence `SessionFactory` owns the lazily created engine and centralized SQLModel sessionmaker. Its engine factory and URL provider can be injected in tests.
- Each Unit of Work creates and owns one session; no session is stored globally. The compatibility `get_session()` helper is a context manager that closes its session on exit.
- The application/service layer owns the Unit of Work scope. Entering the Unit of Work begins a transaction; normal exit commits, exceptional exit rolls back, and both paths close the session.
- Repositories use the Unit of Work session and must not commit or roll back independently. The Unit of Work owns commit and rollback.

## Run tests

```bash
python -m pytest -q -p no:cacheprovider
```

## PostgreSQL integration verification

The default test suite uses isolated SQLite databases and does not require a
PostgreSQL server. To run migration and inbound persistence verification
against a dedicated PostgreSQL test database, set `POSTGRES_TEST_DATABASE_URL`
to a database whose name ends in `_test`, then run:

```bash
python -m pytest -m postgres -q
```

The PostgreSQL tests create a temporary schema and remove it afterward. Do not
point this variable at a production or shared database.

## Receptionist intake and scheduling

The receptionist MVP handles the existing `/inbound` contract for `chat`,
`sms`, `voicemail`, and `phone` intake (the request's channel remains a string
for compatibility). It uses the authenticated principal tenant, an existing
business and contact in that tenant, and the contact's provisioned consent
status. Caller-provided consent, timezone, region, and routing metadata do not
control policy or routing. Provision the business timezone and, when useful,
the contact timezone as IANA names such as `America/Los_Angeles`.

For each business, provision one active `routing_rules` row per weekday:
`weekday` uses Monday `0` through Sunday `6`; `opens_at` and `closes_at` are
local wall-clock times in the business timezone. An overnight range is
supported when the closing time is earlier than the opening time. Set
`after_hours_action` to `voicemail` or `callback`; missing hours are treated as
unsafe configuration and sent to human escalation rather than guessed.

Scheduling uses provisioned active `services`, active `staff`, and future
`appointment_slots` that reference the same tenant and business. Intake
reserves one available slot and creates a proposed appointment. A subsequent
affirmative inbound message confirms the latest proposal for that contact and
marks the slot booked. PostgreSQL protects the occupied interval of every
reserved or booked slot with a tenant/business/staff-scoped exclusion
constraint. The interval includes the slot's `buffer_before_minutes` and
`buffer_after_minutes`; both default to zero for existing slots and must be
set by the trusted scheduling administration path when service buffers apply.
Proposed appointments hold a reserved slot; confirmed appointments hold a
booked slot; cancellation or conflict releases the slot to available. Completed
appointments retain their booked slot as historical occupancy. Maintain slot
availability through a trusted admin path; inbound data cannot create or
change staff, services, or slots.

Urgent phrases and requests the service cannot safely handle create an open
`escalation_tickets` row and a `human.escalation.alert` event in the same
transaction. Appointment confirmations also persist a reminder-prepared
workflow state and event. This phase does not deliver SMS, voicemail, reminder,
or staff alerts through external providers; outbound messages and alert intent
are recorded for a later channel adapter. All conversation, message, workflow,
appointment, escalation, and event writes share the Unit of Work transaction.

## Phase 2A lead import

The regional `tenants.default_business_id` column is the authoritative
business selection for lead, campaign, and contact-timeline operations. Revision
`0042_tenant_default_business` backfills it only when a tenant has exactly one
business. Tenants with no businesses remain unset and receive `404`; tenants
with multiple businesses and no default remain unset and receive `503` until an
operator selects a default. The migration logs one outcome record per tenant
so operators can review the selected defaults and unresolved tenants.

`LEAD_BUSINESS_ID` remains a one-release compatibility fallback only when the
default is unset and the authenticated tenant has exactly one business matching
the configured ID. Every request resolved through this fallback emits a
`tenant_business_scope_legacy_fallback_used` warning. It cannot choose among
multiple businesses and never overrides a persisted tenant default. Import
requests contain a provisioned `contact_id` and a tenant assertion; the
assertion must match the authenticated principal. Requests do not accept a
business ID, and the contact must belong to the resolved default business.

`POST /leads/import` creates a lead source when needed and persists lead,
optional enrichment, score, lifecycle transitions, and events in one Unit of
Work transaction. Enrichment runs through an adapter; the default adapter is a
no-op. Provider failures are captured as an audit event and do not abort the
import. Scores are deterministic (fit 40%, urgency 30%, intent 30%); priority
scores of 65 or higher enter `qualified`. `GET /leads` and `GET /leads/{id}`
are restricted to the same configured tenant/business. No outbound contact is
sent in this phase.

Lead schema changes are in Alembic revision `0004_lead_import`; apply with the
same migration command above before using lead endpoints.

## Phase 2B campaign orchestration

Campaign endpoints use the authenticated principal tenant and its persisted
`default_business_id`, applying the documented one-release fallback only for
an unambiguous single-business tenant. Campaign requests cannot choose a
business. `POST
/campaigns` creates a draft campaign with an audience filter and an ordered,
data-driven sequence. Templates accept `subject` and `body` strings and the
supported placeholders `{{contact_name}}`, `{{business_name}}`, and
`{{company_name}}`. Step delays are seconds from enrollment for the first step
and from the prior step run for later steps.

`POST /campaigns/{id}/enroll` accepts leads only when they belong to the
configured tenant/business, are qualified, meet the minimum priority score,
and have granted consent for the campaign channel. Duplicate enrollment is
idempotent. `POST /campaigns/{id}/trigger` activates a draft campaign and
processes currently due steps. It does not contact an external provider. For
this orchestration-only phase, a `sent` step means the rendered message was
accepted and persisted by the local campaign engine; `delivery_mode` is marked
`simulated`. Eligibility failures create a skipped step record. Campaign,
enrollment, step, state, and completion events are persisted transactionally.

Campaign schema changes are in Alembic revision
`0005_campaign_orchestration`; migrate to `head` before using campaign routes.

## Phase 2C replies, opt-outs, and campaign analytics

`POST /campaigns/{id}/replies` accepts a tenant assertion, enrollment ID, reply
text, and an optional external message ID for idempotency. The campaign channel,
lead, contact, tenant, and business are resolved from persisted campaign records
and trusted configuration. Reply classification is deterministic and stores
only the classification and processing metadata; the reply text is not retained.
Classifications are `positive`, `negative`, `opt_out`, `book_appointment`,
`callback`, and `unknown`.

An opt-out creates or updates a channel-specific consent record to `revoked`,
cancels that enrollment, moves the lead to `opted_out`, and records campaign and
lead events in the same transaction. Future campaign eligibility checks honor
the revocation. The existing contact-level consent remains a prerequisite, and
region/channel policy checks still run before simulated campaign delivery.
No email, SMS, or messaging provider is called by this phase.

`GET /campaigns/{id}/analytics` aggregates sent step records, `step.opened`
events, persisted classified replies, and `campaign.appointment.booked` events.
Positive reply rate is a fraction from 0 to 1 and treats positive, appointment,
and callback classifications as positive intent. Booking request classification
does not itself book an appointment. Open and booked counts depend on those
events being written by a trusted integration/application flow.

The schema is in Alembic revision `0006_reply_optout_analytics`; apply migrations
through `head` before using the new routes.

## Phase 3 geo-aware compliance policy

Compliance decisions use the provisioned business country/region, tenant
configuration, policy profile, country policy, consent records, and suppression
rules. Request `region`, metadata, and `consent_status` fields are never used as
authority. Inbound policy is evaluated before intent classification and
routing. Campaign enrollment and each simulated campaign step recheck policy,
so a later revocation or suppression blocks subsequent work.

Country rules are stored in `country_policies` and seeded by migration
`0007_geo_policy_engine` for US, CA, EU, and an Africa safe-mode profile.
Country-specific African policy must be provisioned by a trusted operator using
the country's code before normal processing is allowed. When a specific
`Business.country_code` is set, that exact country policy must exist; the engine
does not silently apply a broader region's rules to an unknown country.
Unrecognized regions fail closed. `policy_profiles.custom_rules` can add restrictions; an explicit
override is allowed only for a configured business-level custom restriction,
with a configured override policy, actor, and reason. Consent revocations,
expired consent, and suppression rules cannot be overridden.

`consent_records` preserves channel-specific grant, revocation, expiration, and
unknown lifecycle entries. The legacy contact-wide `consent_status=granted`
does not satisfy a channel-specific consent gate; only a trusted channel
consent record does. Legacy denied/revoked contact state remains blocking.
`suppression_rules` target provisioned lead or
contact IDs and can apply to one channel or all channels. `policy_decision_logs`
records each allow/block decision and any override attempt without storing raw
reply text or contact details. There is no public endpoint for policy,
consent, suppression, or override administration; those records must be
provisioned through a trusted administrative path.


## Phase 1D API-key authentication

This is an intentional API contract change: `/inbound`, `/leads`, and
`/campaigns` require `Authorization: Bearer <api-key>`. `/health` and the API
documentation remain public. There is no fallback to `INBOUND_TENANT_ID` for
HTTP authentication. Apply Alembic through `0008_api_key_auth` before using
protected endpoints; startup still does not connect to the database.

Authentication follows header extraction, full-key verification, provisioned
tenant lookup, active grant validation, and `AuthenticatedPrincipal` creation.
Service factories derive their tenant from `principal.tenant_id`. Caller IDs
select resources only within that scope; a mismatched body `tenant_id` returns
403, and unavailable/cross-tenant resources return 404. Missing, malformed,
unknown, revoked, or expired keys return 401. Missing/disabled/expired grants
and insufficient roles return 403. No public endpoint provisions credentials,
tenants, businesses, or contacts.

Roles are explicit tenant-wide grants (no implicit admin or writer-to-reader
inheritance):

| Operation | Required role |
| --- | --- |
| Inbound intake | `inbound_writer` |
| Lead import | `lead_writer` |
| Lead reads | `lead_reader` |
| Conversation reads | `conversation_reader` |
| Campaign creation, enrollment, triggering, replies | `campaign_writer` |
| Campaign details and analytics | `campaign_reader` |

Lead/campaign operations resolve the tenant's persisted default business;
`LEAD_BUSINESS_ID` is only a temporary, tenant-validated fallback for a single
business. Per-business grants and service methods taking a principal directly
remain future authorization work; do not issue a tenant-wide role to an
identity intended to access only one business.

Credential provisioning is a trusted administrative operation:

1. Generate a random key with `app.auth.api_keys.generate_api_key()` (256 bits).
2. In an administrative transaction, insert `ApiKey` for an existing tenant,
   storing only `hash_api_key(key)`, its unique ID, UTC issue/expiry timestamps,
   and `revoked=False`. The key ID is the integration principal ID.
3. Insert `ApiKeyGrant` for that same key ID and tenant with the minimum roles,
   `enabled=True`, and an optional UTC expiration. Persist both atomically.
4. Deliver the raw key once through a secure channel. Never put it in logs,
   source control, URLs, or request bodies. Use HTTPS outside local development.

For an existing tenant in the isolated staging database, the repository
includes an interactive provisioning command. Run it from a private terminal
on a trusted admin machine with the Neon staging URL, never in CI or deployment
logs. It refuses non-staging environments and non-Neon database hosts:

```bash
export ENVIRONMENT=staging
export STAGING_CREDENTIAL_PROVISIONING_ENABLED=true
read -r -s -p 'Staging Neon DATABASE_URL: ' DATABASE_URL; printf '\n'
export DATABASE_URL
python -m app.runtime_entry provision-api-key --tenant-id '<existing-tenant-id>'
unset DATABASE_URL
```

Install the project dependencies in a virtual environment first. The command
asks for confirmation, creates a 90-day key with enabled `lead_reader` and
`conversation_reader` grants in one database transaction, and displays the raw
key once after commit. The dashboard needs both read grants to load its lead
and conversation panels. Use `--expires-in-days N` for a lifetime from 1 to
3650 days. A missing tenant aborts without creating a key. Deliver the key
directly through a secure channel; do not paste it into chat or save it in
logs or source control. This command does not create tenants or expose a
public credential-provisioning endpoint.

For staff schedule/time-off/holiday management, use the same command with the explicit
`--staff-availability-admin` option. This adds only the `staff_availability_admin`
permission to the otherwise read-only key; it does not grant tenant-wide owner/admin
identity. Availability operations still enforce the key's tenant scope, and requests
for businesses or staff outside that tenant are denied. Treat this key as privileged
and distribute it only to authorized workspace administrators:

```bash
python -m app.runtime_entry provision-api-key --tenant-id '<existing-tenant-id>' --staff-availability-admin
```

For admins without a private terminal, open
[ops/staging/provision-dashboard-key.html](ops/staging/provision-dashboard-key.html)
locally in a current browser; do not host it. It generates the raw key in the
browser, with no network requests or browser storage, and creates SQL that
contains only the SHA-256 hash. Run that SQL in the staging Neon SQL Editor,
then copy the displayed key directly into `/dashboard`. Close the page after
copying the key; it cannot be recovered from the generated SQL.

SHA-256 is used for generated high-entropy keys, not human-chosen passwords.
Key/grant validity is checked on each request without a principal cache. To
rotate, provision a replacement and revoke the old key after clients switch;
revocation does not cancel an already executing request. Grant expiry also
limits principal expiry. Database/repository failures fail closed.

Existing behavior tests inject a principal explicitly. `test_api_key_auth.py`
exercises actual verification, persisted grants, dependency resolution, role
checks, and protected routes with isolated SQLite storage. Live PostgreSQL
verification still requires `POSTGRES_TEST_DATABASE_URL`.


## Phase 2A conversation management

Apply migration `0009_conversation_management` before using this version. It
adds `status` and `version` to conversations and a current-assignment table.
Existing conversations start at `open`, version `0`; existing workflow states
are preserved. Management lifecycle and receptionist execution state are
separate. This phase does not resume messages into an existing conversation;
`/inbound` retains its existing create-per-request behavior.

The authenticated principal is passed directly into `ConversationService`.
The service checks validity and roles before opening its Unit of Work, and
uses only `principal.tenant_id` for scope. Requests cannot specify tenant or
business ownership. Creation resolves the business from an already-provisioned
contact. Unknown and cross-tenant resources both produce 403 on these new
routes; older endpoint response contracts are unchanged.

| Endpoint | Required role | Input |
| --- | --- | --- |
| `POST /conversations` | `conversation_writer` | `contact_id`, `channel` |
| `GET /conversations` | `conversation_reader` | `offset`, `limit` (1Â100) |
| `GET /conversations/{id}` | `conversation_reader` | Conversation ID |
| `PATCH /conversations/{id}/status` | `conversation_writer` | `status`, `expected_version` |
| `PUT /conversations/{id}/assignment` | `conversation_writer` | `staff_id` (null to unassign), `expected_version` |

Provision these roles explicitly; writer does not implicitly grant reader.
Roles grant access within the principal tenant, not across tenants. Unexpected
body fields are rejected. Tenant query parameters cannot change authorization.

Allowed lifecycle transitions are `open -> pending/closed`,
`pending -> open/closed`, and `closed -> open`. Closed conversations must be
reopened before assignment changes. Assignment requires active staff in the
same tenant and business, with database foreign keys enforcing the ownership
relationships. One assignment row stores the current assignment; event logs
record changes and the authenticated actor ID.

Responses include `version`. Mutating requests must supply that version;
stale changes return 409 using an atomic version check. Repeating an already
satisfied status/assignment returns the current response without another event
or version increment. This is state-based retry handling, not an idempotency
key for conversation creation. Each successful create request creates a new
conversation.

Conversation updates, assignment updates, and audit events share one Unit of
Work transaction. An event persistence failure rolls back the entire operation.
Tests cover these guarantees with SQLite; live PostgreSQL migration and
concurrency verification remains part of the database integration gate.


## Phase 2B receptionist workflows

Apply migration `0010_receptionist_workflows` before using workflow actions.
The authenticated `workflow_executor` role is required for workflow execution.
`POST /conversations/{id}/workflows/{action}` supports `assign`, `unassign`,
`escalate`, `reopen`, `close`, and `schedule_follow_up`. Every request supplies
an idempotency key; action fields are explicit and unknown body fields are
rejected. Follow-up times must include a timezone and be in the future.

Executions, retry attempts, transition states, follow-up tasks, and action audit
events are persisted under the principal tenant and conversation business.
Idempotency keys are unique per tenant and bound to the workflow, conversation,
and canonical action input. A failed action rolls back its business writes and
stores a retryable failure record; retrying the same key and input runs the
action again. Reusing a key for different input is rejected.

Business-hours evaluation reads active routing rules for the principal tenant
and business and uses the business timezone. `next_business_time` returns the
next valid opening or `None` when no opening exists in the search window.
Escalation evaluation is deterministic: failed delivery takes precedence,
followed by unassigned and response-timeout rules. Run the escalation sweep
from a trusted worker principal with access to the target business. Thresholds
are explicit configuration values on `EscalationRules`.

Workflow transaction and timezone behavior are covered with SQLite tests.
Live PostgreSQL migration and concurrency verification remains part of the
database integration gate.


## Phase 2C outreach execution

The contact-based outreach records are separate from the existing lead-sequence
step runs. Apply migration `0011_outreach_execution` before using the new
endpoints. Campaign creation remains draft; activate before selecting recipients
or scheduling messages. Campaign status endpoints support activate, pause, and
archive; archived campaigns are terminal.

`POST /campaigns/{id}/recipients/select` returns tenant/business-scoped contact
IDs and exclusion counts. Selection applies the existing regional consent and
suppression policy, and already selected campaign contacts are excluded.
`POST /campaigns/{id}/messages` schedules an idempotent message with an
explicit contact, content, and timezone-aware scheduled time. Execute, retry,
delivered, and failed actions are available under `/campaigns/messages/{id}`.

Each send record stores scheduled, sent, delivered, failed, and ambiguous
outcome timestamps/state, a provider-safe failure reason, attempt count, and a
stable idempotency key. A separate attempt ledger stores only identifiers,
call-start/finish times, outcome, provider message ID, HTTP status, and error
code; it never stores message bodies or recipient addresses. Campaign audit
events record the authenticated actor ID and message ID, but do not copy
message content into logs. Rate limits default to 100 tenant and 25 campaign
messages per rolling hour, with four total provider attempts per message.
Without a provider adapter, execution records a definite `sender_not_configured`
failure. A provider response that may have been accepted but was lost becomes
`outcome_unknown` and is never automatically resent; 429 is rescheduled only
when a valid `Retry-After` value is supplied. A manual not-sent reconciliation
requires the `outreach_reconciler` role and a fresh consent/suppression check.

## Phase 4 queue and autonomy runtime

Apply `0014_durable_task_queue` before using queued intake. Queue records are the durable outbox and source of retry/dead-letter status; Redis carries task IDs only. PostgreSQL remains authoritative for task scope, idempotency, workflow state, and events. Configure Redis through `REDIS_URL`, then run:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Queued intake is additive; the existing synchronous `POST /inbound` contract is unchanged. Authenticate with an `inbound_writer` key and provide an idempotency key:

```http
POST /inbound/queue
Authorization: Bearer <provisioned-app-key>
Idempotency-Key: inbound-event-2026-10-06-001
Content-Type: application/json

{
  "tenant_id": "tenant-from-provisioning",
  "business_id": "business-from-provisioning",
  "contact_id": "contact-from-provisioning",
  "channel": "sms",
  "text": "I need to schedule an appointment"
}
```

The authenticated principal supplies tenant authority. The endpoint verifies that the business and contact belong to that tenant and business, then persists the task before returning `202 Accepted`. Repeating the same key and payload returns the same queue task. Reusing a key for different work returns `409`. The payload excludes client region, consent, and routing metadata; inbound workers reload trusted records and call `IntakeService`.

Celery routes tasks to five bounded domain queues: `agent.inbound`, `agent.outreach`, `agent.scheduling`, `agent.escalation`, and `agent.analytics`. Run one worker pool per queue and one Beat process to dispatch due outbox rows and time-based tasks. Example production starting points are:

```sh
celery -A app.queue.celery:celery_app worker -Q agent.inbound --concurrency=4
celery -A app.queue.celery:celery_app worker -Q agent.outreach --concurrency=8
celery -A app.queue.celery:celery_app worker -Q agent.scheduling --concurrency=2
celery -A app.queue.celery:celery_app worker -Q agent.escalation --concurrency=2
celery -A app.queue.celery:celery_app worker -Q agent.analytics --concurrency=2
celery -A app.queue.celery:celery_app beat
```

These concurrency values are initial capacity assumptions, not measured throughput guarantees. Benchmark with the deployment database, broker, providers, and workload before increasing them. Windows development should use Celery's `--pool=solo`; separate concurrent pools are intended for a Linux worker deployment.

Internal producers use `app.tasks.submission.enqueue_task` with a validated `QueueTaskSubmission`; domain task names include `outreach.execute_send`, `scheduling.confirm_appointment`, `escalation.sweep`, and `analytics.refresh_campaign`. The Celery task contains only the durable task ID. Workers claim it in PostgreSQL, enforce a lease, call a registered service handler, and persist success or a sanitized failure code. Retry delay starts at five seconds, doubles per attempt, and caps at five minutes; five attempts are the default. Exhausted tasks enter `dead_letter`. A trusted `workflow_executor` can redrive a dead-letter row in its tenant/business scope. Duplicate broker deliveries are safe because workers claim durable state and each command retains its idempotency key.

Event replay reads the persisted event by tenant, business, and event ID, then queues only that reference. Subscribers register explicitly with `app.workers.event_replay.register_event_subscriber`; subscribers receive the durable event and replay task idempotency key. Worker business rules remain in application services and policy checks; queue code handles delivery and task lifecycle only. Existing conversation workflow history and event tables remain the audit record.

The worker bootstrap hook is optional. Set `WORKER_BOOTSTRAP_MODULE` to an importable module defining `configure_worker_handlers(registry)` to replace a built-in handler with provider-backed deployment wiring. Never place provider credentials in task payloads. The built-in outreach worker has no sender until deployment configures one; existing outreach policy and rate limits still run inside `OutreachExecutionService`.

`NextBestActionService` combines scored lead signals with a persisted policy decision, contactability, business hours, appointment availability, and campaign capacity. `SequenceExperimentService` assigns stable weighted A/B variants per lead and reports delivered-to-conversion rates. Scheduling slots can be ranked by local time, allowed weekdays, and an optional planning horizon. These decision helpers do not replace consent, regional policy, or suppression checks.

Queue, retry, redrive, API acceptance, dynamic routing, experiment assignment, and scheduling ranking have SQLite tests. The queue does not claim live Redis, live provider delivery, or production worker throughput; those require deployment readiness checks.

Campaign creation can include up to four named `sequence_variants` alongside the existing `steps` control sequence. Enrollment deterministically assigns each tenant/business/campaign/lead to one sequence and records the arm in the campaign event. The analytics response includes per-arm enrollment count, sent count, conversion count, and conversion rate; the existing campaign-level metrics remain available.

## Provider integrations (Phase 5)

Provider credentials belong in a protected, read-only secret volume, never in application settings, `.env`, task payloads, or source control. Set `PROVIDER_SECRETS_DIR` to the mount and `WORKER_BOOTSTRAP_MODULE` to `app.integrations.bootstrap_example`. The bootstrap builds tenant-scoped SMS, email, voice, calendar, and CRM adapters. Secret files use the SHA-256 filename of `tenant_id + NUL + business_id` and contain provider selectors (`sms_provider`, `email_provider`, `voice_provider`, `calendar_provider`, `crm_provider`) plus that scope's credentials and configuration.

Supported adapters include Twilio SMS and voice, SMTP email, Google Calendar, and HubSpot or Salesforce CRM. Configure Twilio inbound SMS to `POST /webhooks/sms?tenant_id=...&business_id=...` and set the exact public URL in `sms_inbound_webhook_url`. Configure the Twilio call callback at `/webhooks/call` and set `call_webhook_url`. Email and CRM callbacks use `/webhooks/email` and `/webhooks/crm`, scoped with those query parameters and signed with the configured callback secret. Verified webhook events are idempotently stored in `provider_webhook_events`; provider attempt metadata is stored in `provider_interaction_logs` without credentials or message content. Inbound SMS must match a contact provisioned under that tenant and business and is sent through the existing intake queue and policy checks. Unmatched-sender event persistence is disabled by default. To enable its short-lived operator-review record, explicitly set `SMS_UNMATCHED_SENDER_PERSISTENCE_ENABLED=true` and provide the protected server-side `SMS_UNMATCHED_SENDER_HMAC_KEY` (at least 32 bytes of high-entropy key material; never commit or log it). When enabled, the event stores only `MessageSid`, `body_length`, and an HMAC-SHA256 sender pseudonym in `from_hmac_sha256`; it never stores the raw `From` number or message body. The HMAC is pseudonymized personal data, not anonymized data, and is subject to the same retention limit. If persistence is enabled without the key, the webhook fails closed with HTTP 503. The persistence setting defaults to false in every environment. Inbound email replies use `POST /webhooks/email/inbound?tenant_id=...&business_id=...`; configure `inbound_email_address` and a high-entropy `email_inbound_webhook_secret` in that business secret file. The trusted mail gateway sends JSON `{ "from": "customer@example.com", "to": "inbox@example.com", "message_id": "provider-id", "text": "reply" }` with `X-Provider-Signature: sha256=<HMAC-SHA256 of the exact raw body>`. The endpoint matches the provisioned email, persists webhook idempotency, applies opt-outs immediately, and queues other replies for intake. For chat that should execute asynchronously, use the authenticated `POST /inbound/queue`; `/inbound` remains the backward-compatible synchronous API.

#### Unmatched-sender SMS retention

Unmatched-sender event data has a maximum retention period of 30 days from `created_at`. The operator CLI is tenant- and business-scoped, uses the same cutoff for legacy raw sender numbers, newer HMAC pseudonyms, and provider MessageSids. It replaces the old MessageSid idempotency key with an opaque row-derived key and keeps only non-identifying event metadata after redaction. Its default is a dry run; review the aggregate count before using `--execute`. Execution appends one count-only `sms.unmatched_sender.redaction` event when rows are changed. A repeat execution is a no-op. No message body is stored and there is no automatic replay path; investigate a message through the Twilio Message Logs procedure instead.

Run this command as a protected deployment one-off or scheduled data-lifecycle job, with the application database credentials and both scope identifiers supplied through the deployment's protected execution context:

```bash
python -m app.workers.sms_retention --tenant-id <tenant-id> --business-id <business-id>
# After reviewing the dry-run count:
python -m app.workers.sms_retention --tenant-id <tenant-id> --business-id <business-id> --execute
```

The command does not create a schedule or run automatically. For staging historical rows, first run the dry-run against the staging database and review the count; execute the redaction separately only after that review. Keep production unmatched-sender persistence disabled until the retention code is deployed and its operational job is approved.



The Cloudflare voice Worker uses the separate voice-gateway credential to resolve a dialed number and to submit call-scoped consent, CRM capture, and booking turns. A call turn is accepted only after the server has persisted affirmative transcription consent and the Call SID is bound to the resolved tenant, business, caller, contact, and lead. `POST /voice/calls/turn` delegates appointment availability and confirmation to the existing tenant-scoped scheduler; callers choose from numbered spoken options. Voice responses omit the online action link. Cancellation and rescheduling requests are handed to staff rather than creating a second booking. Per-call turn results store a keyed HMAC digest and action outcome, not the spoken utterance; transcript text remains in the Worker transcript store with its 30-day purge policy. The Worker must not be deployed until its protected staging validation, Cloudflare secrets, consent gate, and runtime configuration are verified.

Before production, configure sandbox credentials and callback URLs in the secret manager, apply the current migration head stated in the Database schema section, run provider tests, then exercise a controlled sandbox message and callback. Outbound outreach uses a fail-closed delivery policy. A provider request that may have been accepted but whose response is lost is recorded as `outcome_unknown`; it is never automatically resent. The same policy is applied to Twilio, SendGrid, and SMTP because a stable request header or Message-ID is not a universal provider-side deduplication guarantee. A 429 is safely rescheduled using `Retry-After`; other 4xx responses and known pre-connect failures are recorded as definite failures. Delivery callbacks reconcile unknown outcomes when configured; otherwise an authorized `outreach_reconciler` must explicitly confirm that the message was not sent before it can be rescheduled. The reconciliation action re-runs consent and suppression policy.

Provider secret file examples use these keys (values are supplied by the secret manager):

- Twilio SMS/voice: `sms_provider=twilio`, `voice_provider=twilio`, `account_sid`, `auth_token`, `from_sms` or `from_call`, `status_callback_base_url`, `sms_inbound_webhook_url`, `call_webhook_url`, `voicemail_action_url`, and `recording_enabled=false` unless recording is approved by policy.
- SendGrid: `email_provider=sendgrid`, `api_key`, `from_address`, and `email_webhook_public_key` copied from Signed Event Webhook configuration. Its open, click, bounce, and complaint events are signature checked and durably recorded.
- SMTP alternative: `email_provider=smtp`, `host`, `port`, `from_address`, optional `username` and `password`, plus `starttls` or `implicit_tls`.
- Google Calendar: `calendar_provider=google`, `access_token`, and `calendar_id`. The adapter lists events in a time range and supports event creation and cancellation; pass attendee addresses in event data to deliver invites.
- HubSpot/Salesforce: `crm_provider=hubspot` with `access_token`, or `crm_provider=salesforce` with `instance_url`, `access_token`, `api_version`, and configured external ID field names. CRM sync operations use the existing durable sync service; CRM event callbacks are authenticated and stored for reconciliation.

The application has no provider credentials in configuration. Deployments must provision per-business secret files, migrate the database, configure the worker bootstrap, register provider callback URLs, and run sandbox exercises. No live provider credentials or sandbox tenant were available for this verification run.

Signature specifics: Twilio callbacks use `X-Twilio-Signature` and the tenant-scoped auth token. SendGrid uses its signed Event Webhook ECDSA public key in `email_webhook_public_key` and the timestamp/signature headers. The CRM webhook endpoint currently expects an `X-Provider-Signature` HMAC-SHA256 using `crm_webhook_secret`; configure a trusted gateway to validate native HubSpot/Salesforce signatures and forward only verified requests when those native formats differ.

## End-to-end workflows (Phase 6)

Appointment confirmation is an explicit durable transition. An authorized `workflow_executor` can retrieve a tenant-scoped appointment with `GET /appointments/{id}`, confirm it with `POST /workflows/confirm-appointment` and body `{"appointment_id":"..."}`, or cancel it with `POST /appointments/{id}/cancel` and body `{"reason":"Customer request"}`. A contact can use the same endpoint with the appointment action `token` in the body; the capability is matched to the path ID server-side and determines the trusted tenant. Confirmation/cancellation changes the local appointment and reserves/releases its local slot in a transaction, writes an event, and creates an idempotent scheduling queue task in that same transaction. Calendar create/cancel operations run from `scheduling.calendar_sync`; configure a tenant-scoped `calendar_provider` in the worker bootstrap. Calendar create requests use the appointment ID as their stable idempotency key. A provider outage leaves the appointment durable while the queue retries and ultimately dead-letters exhausted work.

`GET /campaigns/{id}/funnel` returns the same persisted campaign conversion counts and variant metrics as `/analytics`. Human staff can resolve an escalation with `POST /escalations/{id}/resolve` and `{"resolution":"..."}`; this writes the status and `escalation.resolved` event under the authenticated tenant.

Migration `0016_phase6_workflow_fields` adds appointment calendar/CRM/correlation references, contact channel/language preferences, and escalation resolution details. Apply it with `alembic upgrade head` before deploying this release.

Set `WORKFLOW_DRY_RUN=true` on workers to persist delivery intent and report provider-bound message, calendar, CRM, and staff notification tasks as planned without calling those providers. The database workflow still advances, so use an isolated test tenant and inspect durable events, messages, appointments, and provider interaction logs. This is a worker-wide setting rather than a request-level switch.

Vertical flow configuration remains business-owned: healthcare can use intake, proposed appointment, confirmed calendar event, then follow-up; legal can intake a matter, route document questions to the configured knowledge service, then schedule a consultation; real estate can qualify a lead, propose a viewing, then trigger follow-up. These domain templates require business policy, provider secrets, staff, services, appointment slots, consent records, and contact preferences before activation. Calendar availability is checked when proposing and confirming; provider-side create failures retry and eventually dead-letter for staff review.

Troubleshooting: missing calendar configuration is retried then dead-lettered as `calendar_provider_not_configured`; inspect the scoped queue task and configure the tenant/business adapter before redrive. CRM sync remains optional and should be reconciled from its durable sync records; CRM outages do not invalidate an appointment. A cancelled or unconsented contact is stopped by the policy service before any future outbound delivery. Provider-backed delivery and calendar/CRM sync require configured tenant/business secrets and sandbox verification.

## Phase 6 runtime notes

This section supersedes the older receptionist workflow notes above. Outbound SMS/email responses are policy checked, recorded on the message, and queued to the outreach worker; chat responses are returned by the synchronous chat endpoint. Confirmed appointments enqueue calendar sync, 24-hour/1-hour reminders when still upcoming, completion follow-up, and optional CRM activity records. Calendar availability is checked when proposing and again when confirming; conflicts release the prior slot and propose another available slot. Outreach replies classified as appointment requests enqueue the same scheduling proposal service and carry campaign/enrollment links through booking and completion analytics.

Historical Phase 6 schema baseline: `0024_outreach_dry_run_status`. For deployments, apply the current migration head stated above. Set `WORKFLOW_DRY_RUN=true` on workers to record outbound SMS/email, calendar, CRM, and staff notification plans without provider calls. Legacy campaign message execution also runs from the durable outreach queue; dry-run marks the message `dry_run` and does not call the provider. Escalation tickets are durable and available in the authenticated inbox; configure staff email and a knowledge adapter for those optional integrations.

### Phase 6 workflow updates

General customer questions are classified separately from scheduling and business-hours requests. `FAQService` is the knowledge boundary: until a trusted tenant/business knowledge adapter is configured, it returns a transparent Ã¢ÂÂteam will follow upÃ¢ÂÂ fallback and records `faq.answer.generated`; it does not invent factual answers. The resulting message still passes the outbound policy gate.

Human escalation tickets appear in the authenticated dashboard inbox at `GET /escalations?status=open` (filter by `in_progress`, `resolved`, or `escalated_to_human`; paginate with `offset` and `limit`). The endpoint is tenant-scoped and requires `workflow_executor`. Staff can resolve through `POST /escalations/{id}/resolve` with `resolution`; to send an approved answer to the customer, also provide `response_to_contact`. That reply is durably queued and rechecked against current consent and suppression before provider delivery. The `human.escalation.alert` event is the durable alert/inbox signal; an external Slack/email notifier still requires deployment wiring.

A negative outreach reply cancels the active enrollment, clears its next-step timer, closes the lead, and records lead and campaign events. Positive replies retain the scheduled sequence; booking replies use the appointment proposal workflow. Opt-outs revoke channel consent and cancel enrollment atomically.

### Phase 6 vertical examples

All examples use previously provisioned tenant, business, contact, channel consent, and provider configuration. Never include caller-supplied region or consent metadata; policy reads trusted persisted configuration. Replace the IDs below with provisioned values.

Healthcare receptionist intake:

```json
{
  "tenant_id": "tenant-123",
  "business_id": "clinic-456",
  "contact_id": "contact-789",
  "channel": "sms",
  "text": "I need an appointment for a consultation"
}
```

Post this to `/inbound`. Configure clinic services, active staff and slots, Google Calendar, approved SMS delivery, and contact SMS consent. A confirmed booking queues calendar sync, reminders, CRM activity when configured, and post-appointment follow-up.

Legal intake document request:

```json
{
  "tenant_id": "tenant-123",
  "business_id": "firm-456",
  "contact_id": "contact-789",
  "channel": "chat",
  "text": "What documents should I bring to my consultation?"
}
```

Until a trusted knowledge adapter is supplied, the FAQ response says that staff will follow up. Configure legal intake guidance in the business knowledge adapter before relying on automated factual answers. Appointment requests use the same configured service, staff, slot, and policy workflow.

Real estate outreach campaign:

```json
{
  "tenant_id": "tenant-123",
  "name": "Viewing follow-up",
  "channel": "email",
  "audience_filters": {"minimum_priority_score": 65},
  "steps": [
    {"delay_seconds": 0, "template": {"subject": "Property viewing", "body": "Would you like to schedule a viewing?"}},
    {"delay_seconds": 86400, "template": {"subject": "Viewing follow-up", "body": "Would another viewing time work for you?"}}
  ]
}
```

Create the campaign in the tenant-scoped campaigns API, enroll eligible leads with recorded consent, and trigger the campaign. Configure contact email preferences, provider credentials, property context in the approved enrichment/template path, and calendar slots for viewings. Positive booking replies create an outreach-linked appointment proposal; negative replies close the lead and stop its sequence; opt-outs revoke consent and stop future delivery.

To dry-run outreach delivery, set `WORKFLOW_DRY_RUN=true` for workers and inspect message `delivery_status` and workflow events; dry-run does not validate provider delivery. Keep Calendar/CRM adapters on sandbox configuration when executing appointment workflows. For a blocked send, inspect the policy decision and contact consent/suppression records. For calendar conflicts, the workflow releases the old proposal and generates another; for CRM outages, inspect the independent `crm.sync_activity` queue task and redrive after configuration is repaired.

Appointment proposals persist the offered slot IDs (`proposal_slot_ids`) in their appointment record and present the available choices as numbered local times. SMS/chat replies accept `1`, `2`, `3`, `option 2`, and ordinal forms; the worker rechecks and atomically reserves the exact offered slot. If another booking claimed it or Calendar now reports a conflict, the proposal is released and alternate choices are sent. Proposals also include a `PUBLIC_APP_URL/appointments/action?token=...` link. Only the SHA-256 token hash is stored on the appointment. A customer web client submits `{ "token": "...", "slot_number": 1 }` to `POST /workflows/confirm-appointment`, or `{ "token": "...", "reason": "..." }` to `POST /contact/appointments/cancel`; these requests do not accept tenant, business, contact, or appointment IDs. Confirmation reuses calendar conflict checks and queues calendar, CRM, and reminder work. Set `PUBLIC_APP_URL` to the deployed customer web application origin; this repository provides the API contract, not a customer web page. Historical Phase 6 behavior requires schema revision `0024_outreach_dry_run_status`; deployments must use the current migration head stated above.

Business-wide lead conversion is available at `GET /businesses/{business_id}/funnel` for principals with `campaign_reader` or `workflow_executor`. The endpoint verifies the business under the authenticated tenant and returns lead, contacted, replied, booked, completed, and converted counts. Campaign funnel analytics remain available at `GET /campaigns/{id}/funnel` and expose campaign-specific delivery, reply, booking, completion, and variant counts.

### Staff escalation notifications and FAQ configuration

Provision each active `staff` row with its email address to receive urgent escalation alerts. `EscalationService` writes the ticket, alert event, and idempotent `escalation.notify_staff` task in one transaction. Workers send a PII-minimized notice through the tenant/business email adapter; exhausted provider failures follow the normal retry/DLQ path. Tickets remain available in `GET /escalations` if no staff email is configured or notification delivery fails. The notification task key is stable per ticket and staff member.

To enable exact FAQ responses, configure the worker bootstrap and include a business-scoped `faq_entries_json` value in its protected tenant/business configuration. It is a JSON array, for example `[{"question":"What are your hours?","answer":"Monday through Friday, 9 AM to 5 PM."},{"keywords":["parking"],"answer":"Street parking is available."}]`. Exact-question and unique keyword matches return the configured answer. Missing or ambiguous matches use the human follow-up fallback; malformed configuration fails the task visibly and retries before DLQ. Historical Phase 6 behavior was introduced at `0024_outreach_dry_run_status`; deployments must use the current migration head stated above.

## Phase 8 optimization feedback

Apply migration `0025_optimization_feedback` before running the optimization API or worker. Feedback is stored in `feedback_events`; recommendations, metrics, feature flags, and audit records are scoped by tenant/business. Recommendation generation, review, rollout, rollback, and manual feedback are auditable. The capture layer bounds event payloads, rejects common PII field names, and replays supported durable workflow and campaign events idempotently.

Configure `OPTIMIZATION_MIN_SAMPLE_SIZE` (default `30`), `OPTIMIZATION_CONFIDENCE_THRESHOLD` (default `0.75`), and `OPTIMIZATION_DRY_RUN` (default `false`). Variant, timing, and routing recommendations require minimum sample sizes and a two-proportion normal-approximation confidence gate; lead scoring compares signals using Fisher's z approximation. These confidence calculations are approximations over aggregated event counts, so use controlled experiments for high-impact changes. A/B test groups remain isolated. Timing analysis currently uses UTC send hour and an `unknown` segment when trusted segment data is unavailable.

Run a scoped analysis from the repository root:

```powershell
.\.venv\Scripts\python.exe -m app.workers.optimization_batch --tenant-id tenant-1 --dry-run
.\.venv\Scripts\python.exe -m app.workers.optimization_batch --tenant-id tenant-1 --business-id business-1
```

Dry-run computes recommendations and idempotently backfills replayable feedback, but does not store recommendations or metrics and does not change feature flags. The daily Celery beat task analyzes each provisioned business. A recommendation must be approved through the authenticated review API before it changes a feature flag. Approval starts at 10%; the rollout monitor advances to 50% and then 100% when the minimum sample is available, and rolls back to the saved configuration after a conversion drop greater than 10%. Optimization cannot change policy or compliance rules.

Grant `optimization_reader` to read `GET /optimization/metrics`, `GET /optimization/recommendations`, and `GET /optimization/audit`; grant `optimization_approver` to approve or reject recommendations; and grant `optimization_feedback_writer` to submit outcome feedback to `POST /optimization/feedback`. Tenant comes from the authenticated principal and business from `LEAD_BUSINESS_ID`; callers cannot choose either scope. Review with:

```powershell
Invoke-RestMethod http://localhost:8000/optimization/recommendations -Headers @{ Authorization = "Bearer $API_KEY" }
Invoke-RestMethod -Method Put http://localhost:8000/optimization/recommendations/00000000-0000-0000-0000-000000000000/approve -Headers @{ Authorization = "Bearer $API_KEY" }
```

The Grafana overview includes optimization recommendations and audit panels. Compare conversion outcomes before advancing a rollout. To rollback immediately, disable the business-scoped `optimization.*` feature flag or restore its saved `previous` configuration; the automatic monitor also records rollback decisions. Inspect the scoped audit trail before retrying a change.

Phase 8 operational updates: `GET /optimization/next-best-actions/{lead_id}` derives the lead state from persisted feedback and checks persisted channel consent/suppression policy before ranking send actions. Each recommendation is recorded for audit and later action/outcome learning. The daily analytics job also monitors approved flags against captured treatment/control exposures and records rollout advancement or rollback. For a confirmed appointment that has ended without attendance, an authorized feedback writer can post `event_type: "appointment_no_show"` with the scoped `appointment_id`; the service derives campaign, lead, contact, and correlation from the appointment record and uses a stable idempotency key. Campaign funnel snapshots are available from `GET /optimization/metrics`. Prometheus rules alert on durable batch failures and any automatic rollout rollback; Grafana includes recommendation and rollout activity panels.

Escalation tickets now persist an assigned staff member. The assignment uses a stable contact hash when there is not enough history; after three or more recorded resolutions per staff member, it prioritizes higher customer satisfaction and shorter resolution time. Notifications go to the assigned staff member when an email is available and otherwise use the configured active staff recipients. Staff can include `customer_satisfaction` (1Ã¢ÂÂ5) when resolving a ticket; the value is stored only as bounded optimization feedback. Historical escalation assignment behavior was introduced at `0026_escalation_staff_assignment`; deployments must use the current migration head stated above.

## Phase 9 regional deployment and data residency

Apply migration `0027_regional_residency` before deploying regional routing. Supported deployment regions are `us-east-1`, `us-west-2`, `ca-central-1`, `eu-west-1`, `af-south-1`, and `af-east-1`. EU region configurations name an EU country; Africa configurations name a country and begin in safe mode until an active country policy exists. Unknown regions and countries fail closed. Legacy tenants are migrated to one approved, colocated region based on their existing tenant region.

Each API and worker deployment must set `DEPLOYMENT_REGION_ID`, `DATABASE_REGION_ID`, and `REDIS_REGION_ID` to the same region. Production settings reject mismatched database, Redis, and process regions. Run separate regional deployments and databases; these settings validate placement but do not provision cloud infrastructure, global DNS, replication controls, or regional Redis itself. Route a tenant to a region only after provisioning its regional tenant configuration; workers reject queued work addressed to a different region. Do not configure database replicas or backups outside `allowed_storage_regions` without explicit `region_residency_approver` authorization.

Provision a tenant's approved region with `POST /tenants/{tenant_id}/regions/enable`. `region_admin` can enable a region, `region_default_approver` is required to change the default, and cross-region storage requires `region_residency_approver`. Keep `allowed_storage_regions` colocated by default. Configure each provider's data region explicitly in `provider_preferences` (for example, `sms_region`, `email_region`, `voice_region`, `calendar_region`, or `crm_region`) and ensure it is in the approved storage-region list. Provider credentials remain in the secret manager; region-scoped bootstrap keys use the provider key with a region suffix such as `TWILIO_ACCOUNT_SID__EU_WEST_1`. Missing provider-region approval blocks provider delivery for regionally provisioned tenants.

Use `GET /regions` to inspect the deployment catalog, `GET /tenants/{tenant_id}/regions` for the authenticated tenant's configuration, and `GET /regions/{region_id}/policy` for its country policy and safe-mode status. Policy overrides can only add blocked channels and require `region_policy_approver`; they cannot grant an otherwise prohibited action. Regional feature flags use `PUT /regions/{region_id}/feature-flags`, deterministic percentage rollout, and `region_release_manager`. Policy, consent, residency, and compliance flags are rejected by this generic release path and require the separate policy approval process. Inspect recorded decisions at `GET /regions/{region_id}/audit`.

US defaults support state-specific restrictions through trusted `Business.jurisdiction_code` and country policy `state_rules`; configure state rules conservatively and keep call-recording consent checks enabled. Canada uses the CASL country policy and opt-out gate. EU configuration requires country-level policy, lawful-basis provenance, minimization, and deletion handling. Africa country policies are seeded in safe mode; provision reviewed country rules before enabling communication channels. This application supplies policy gates and audit evidence; legal review and cloud-provider residency guarantees remain deployment responsibilities.

Region timezone is used for business-hours evaluation when a business-specific timezone is absent. Campaign templates can provide localized values under `locales`, for example `{"locales":{"en":{"subject":"Hello","body":"Welcome {{contact_name}}"},"fr-CA":{"subject":"Bonjour","body":"Bienvenue {{contact_name}}"}}}`. The contact's provisioned language takes precedence, then the region language and business default. Region-specific operation counts are exposed as `regional_operations_total` and included in the Grafana operations dashboard; tenant and business identifiers are not metric labels.

For each environment, deploy one API/worker set and durable queue per region, keep routing and secrets in protected deployment configuration, and test policy, provider, and failover behavior in that region before traffic cutover. Roll back regionally by routing traffic away, disabling the affected region feature flag, and restoring the prior deployment configuration; preserve the regional audit records. The catalog and settings do not create nearest-region DNS or automatic cross-region failover on their own.

Configure optional region-specific retention periods in `retention_policy` when enabling a region. Supported categories are `contact_days`, `conversation_days`, `message_days`, `event_days`, `audit_days`, and `analytics_days`; each value is 1Ã¢ÂÂ3650 days. The values are reviewed and persisted as regional policy metadata. Automated deletion/retention execution remains the responsibility of the deployment's scheduled data lifecycle jobs.

## Phase 10 dental clinic onboarding

The first self-serve vertical is `healthcare_dental`. The template includes sequential questions for service type, reason for visit, optional insurance provider, and preferred date; dental service durations; clinic hours; reusable patient messages; escalation phrases for urgent symptoms and clinical advice requests; and booking, no-show, and satisfaction metrics. Onboarding copies defaults into a tenant/business profile so each clinic can customize its own configuration.

The authenticated Remix admin app is in `web/`. Run it with Node.js and npm:

```powershell
cd web
npm install
$env:VITE_PLATFORM_API_URL = "http://127.0.0.1:8000"
npm run dev
```

Open `http://localhost:3000`. The API key is held in browser memory for the session and is sent only to the API. Grant the principal `business_onboarder` for template retrieval, provisioning, health checks, and go-live. Configure the API's CORS or same-origin reverse proxy for the admin origin before deployment. The UI selects Twilio and Google Calendar by default; optional SendGrid/SMTP and HubSpot/Salesforce adapters can be selected. Put provider credentials in the protected tenant/business secret manager. Health checks verify required credential configuration and region policy; they do not make live provider API calls.

The Phase 7 onboarding feature was introduced at `0028_dental_vertical_onboarding`; for deployments, apply the current migration head stated above. Select the tenant's already approved region; the client cannot set tenant identity, policy, or residency. The backend validates timezone and region against tenant configuration, then persists the business, profile, hours, services, staff, and regional audit record transactionally. The `POST /businesses/{business_id}/onboarding/go-live` action requires a passing health check.

For intake, provision the patient/contact and consent through trusted flows, then call `POST /businesses/{business_id}/vertical-intakes` with `contact_id`, channel, and an idempotency key. Submit each sequential response to `/businesses/{business_id}/vertical-intakes/{session_id}/answers` with a new idempotency key. Every answer is persisted with the conversation and event. Urgent symptom phrases create a human escalation. Completed intake proposes a slot through the existing scheduling service and queues a policy-checked response.

The current scheduler consumes future `appointment_slots` provisioned for the clinic's staff and services; the onboarding screen does not create those slots. Use the existing trusted scheduling administration path to seed availability before accepting appointment requests. The calendar adapter then checks conflicts and the confirmation workflow creates the calendar event. Provider sends remain policy-gated and idempotent.

For overdue patient recall, create a normal campaign and its sequence through the campaign APIs, then call `POST /businesses/{business_id}/vertical-outreach/enroll-overdue` with its campaign ID and month threshold. The service selects contacts using persisted `last_visit_at`, excludes contacts without current channel permission or with suppression/opt-out, and enrolls eligible contacts through the existing durable campaign workflow. The campaign pipeline owns delivery, reply classification, bookings, opt-out, and funnel metrics.

The UI health check reports missing required adapter configuration, region approval, country policy, staff, hours, or service setup. Optional provider checks are informational and do not block launch. For initial rollout, configure provider sandbox credentials and clinic availability, complete a test contact intake, confirm a proposed slot, and inspect provider delivery and workflow audit events before enabling production traffic. The onboarding browser UI has not been dependency-installed or built in this environment when Node/npm are unavailable.


## License and intellectual property

Agent Platform is proprietary software. Copyright (c) 2026 SIREMMYBUSINESS. All rights reserved. Unless expressly authorized in a separate written agreement, this repository may not be copied, modified, redistributed, sublicensed, or commercially exploited. Access to this repository does not grant a license. Third-party dependencies and assets remain subject to their own license terms; see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md). Customer data ownership and permitted platform processing are governed by applicable customer agreements and privacy terms.


## Bilingual voice receptionist

Inbound voice supports English and Spanish through the same voice gateway, call capture, and booking workflow. A bilingual 30-day transcription disclosure is delivered before the consent gate opens. Nova-3 language detection carries the dominant language to backend intent and appointment handling, while Worker prompts and Aura-2 speech output follow that language. Booking availability and confirmation still come only from the existing tenant-scoped scheduler.

## Control-plane API-key credential separation (staging, opt-in)

The control DB has its own migration chain. It creates only the tenant home-region directory, append-only assignment audit, API-key hash records, and tenant-scoped grants. It does not create customer tables such as tenants, contacts, messages, appointments, campaigns, or queues.

For a dedicated staging control database, run the independent migration command with `CONTROL_DATABASE_URL` supplied through the secret environment/file mechanism:

```bash
python -m alembic -c alembic-control.ini upgrade head
```

To copy one tenant's existing API-key hashes and grants without deleting or altering regional source rows, use a private TTY in staging after the control schema and active tenant assignment exist. Set the explicit staging guard `CONTROL_PLANE_CREDENTIAL_MIGRATION_ENABLED=true` for this maintenance window, then:

```bash
python -m app.admin.migrate_api_keys_to_control_plane --tenant-id <tenant-id> --actor-id <operator-id> --change-reference <ticket-id>
```

The copy is tenant-scoped and idempotent; it copies only hashes, IDs, revocation, expiry and grants. Cross-database transactions are not atomic, so rerun safely after an interruption and inspect conflicts before retrying. It never prints or handles raw API keys and never deletes source rows.

Keep `CONTROL_PLANE_API_KEYS_ENABLED=false` until all existing credentials for the intended tenant set have been copied and validated. To opt-in at staging only, ensure `CONTROL_DATABASE_URL` points to a distinct control database and enable the control-plane API-key flag. This credential-auth switch does not enable regional routing; keep `TENANT_REGION_ROUTING_ENABLED=false` until the separate routing gates are complete. When enabled, `ap_...` credentials are verified against control-plane tables; workspace session credentials continue to use regional identity tables. New dashboard keys are provisioned in the control DB through the same staging TTY key-provisioning command. This is a staging procedure only—not a production rollout, tenant data migration, or residency guarantee.
