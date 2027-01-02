# Railway-native PostgreSQL recovery plan

## Purpose and change boundary

This document defines a reviewable Railway-native recovery plan for the Agent Platform production PostgreSQL service. It is planning documentation only.

**This change does not upgrade the Railway plan, create or restore a backup, enable PITR, configure a backup schedule, change a volume, redeploy/restart a service, or dispatch a workflow.** Each such operation requires a separate explicit approval after review of current plan entitlements, cost, impact, and recovery procedure.

## Verified production snapshot

Read-only Railway inspections on 2027-01-02 observed:

- Workspace: `siremmybusiness's Projects`; current workspace plan: **Free**.
- Production Postgres service: standalone PostgreSQL 18.7 template.
- Volume: 500 MB, mounted at `/var/lib/postgresql/data`; observed usage approximately 126 MB.
- Point-in-time recovery: disabled.
- Backup schedules: none configured.
- One existing manual backup was listed: `Pre-Security-Patch Backup`, created 2026-12-13 10:11:33 UTC, 130 MB total / 61 MB unique, with listed expiry 2027-01-12 10:11:33 UTC.

These are observations at inspection time, not a live health assertion. The listed historical backup is an existing snapshot, but its recoverability has not been validated by a restore rehearsal from that exact backup; it does not satisfy the migration backup gate. Recheck the service, plan, backup inventory, expiry, and available restore actions immediately before any operational decision.

Railway's published feature matrix currently lists volume backups and PITR for Pro and above. The observed Free plan therefore does not provide a basis to assume that new scheduled volume backups or PITR can be enabled. Confirm entitlement in the Railway workspace before budgeting or authorizing an upgrade.

## Railway-native layer

### Option A — managed volume backups

If an approved plan includes the feature:

1. Confirm backup entitlement and the exact supported schedule choices in the production workspace.
2. Propose daily, weekly, and monthly coverage based on an approved RPO and retention requirement.
3. Review the documented retention windows and volume-size implications.
4. Confirm the backup inventory exposes immutable identifiers, timestamps, size, and expiry.
5. Restore a selected backup into a **new, isolated Postgres service** in the same project/environment, never over the production service.
6. Validate database identity, Alembic revision, critical tables/indexes/constraints, application compatibility, and measured restore time.
7. Keep the source service untouched until the recovery test has been independently reviewed.

Do not interpret an enabled schedule or a green backup status as proof of recoverability. Only a restore from a selected backup demonstrates that the recovery point can be used.

### Option B — point-in-time recovery (PITR)

Railway documents PITR for PostgreSQL using WAL archiving to a Railway-managed storage bucket. Enabling PITR configures archive-related variables and redeploys the database service; it is therefore a production configuration change with service-impact considerations.

Before proposing enablement:

- Confirm Pro entitlement, current supported Postgres template/version, volume capacity, and pricing.
- Confirm the initial base backup has completed; the usable recovery window begins only after that base backup.
- Review the documented WAL/archive retention and the operational implications of archive credentials.
- Confirm a maintenance window, application/worker connection behavior, and post-redeploy verification.
- Test PITR restoration into a **new** Postgres service and validate the exact requested timestamp/recovery point.

PITR restore creates a new service and leaves the source service in place. Do not direct traffic to the restored service until independent validation and an explicit cutover decision.

### Cost and security review

Railway documents storage and egress charges for backup/PITR data. Before an upgrade or enablement, capture the current plan price, volume usage, expected backup/WAL growth, retention, restore/egress charges, and applicable credits from the workspace billing page. Do not estimate total cost from the current volume size alone.

PITR archive credentials have read/write access to the archive bucket; they are not read-only credentials. Review their exposure and rotation separately from the application's database credentials. Keep production DSNs and archive secrets out of source control, workflow logs, artifacts, and this runbook.

## Recommended layering

Railway-native recovery should be the first layer for platform-integrated snapshots and PITR, once entitlement and cost are approved. An independent encrypted logical-backup pipeline should be the second layer, stored outside Railway under a separately controlled identity and retention policy.

The independent pipeline is proposed separately in [PR #268](https://github.com/SIREMMYBUSINESS/agent-platform/pull/268). It is not yet an enabled service. A successful logical dump/restore rehearsal in an ephemeral Railway Sandbox proves the dump/restore method, but it is not a durable retained backup and does not replace a restore from the exact independent object or Railway recovery point.

## Operational gates

No Railway-native change may proceed until all are satisfied:

- Fresh read-only verification of production project, environment, Postgres service, volume, plan, current revision, backup inventory, and PITR state.
- Written RPO/RTO, retention, restore-test, and cost approval.
- Reviewed change plan describing whether enabling the feature redeploys/restarts the database and how connections will be handled.
- Explicit user authorization for the exact operation (plan upgrade, schedule creation, PITR enablement, backup creation, or restore are separate actions).
- A tested restore procedure targeting a new isolated service.
- Post-change verification and evidence captured without exposing secrets.

The migration to `0046_redundant_index_cleanup` remains blocked until a durable recovery point is retained and a restore rehearsal from that exact recovery point succeeds, alongside the other migration preflight and quiescence gates. The existing 2026-12-13 manual backup and the ephemeral Sandbox rehearsal do not satisfy this requirement.

## References

- [Railway volume backups](https://docs.railway.com/volumes/backups)
- [Railway point-in-time recovery](https://docs.railway.com/volumes/point-in-time-recovery)
- [Railway managed database features](https://railway.com/features/managed-databases)
- [Railway volume reference and plan sizes](https://docs.railway.com/volumes/reference)
