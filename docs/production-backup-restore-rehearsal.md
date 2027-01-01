# Manual production backup and disposable restore rehearsal

## Purpose and authority boundary

This workflow creates a recovery-evidence artifact before the separately gated production migration window. It is manual-only and requires explicit dispatch authorization plus approval of the protected GitHub `production` environment.

It does **not** stop or restart production services, pause producers, run migrations, mutate queues, call providers, or authorize any later operation. It does not replace the live read-only migration preflight or the post-migration recovery inventory.

## Data path

1. GitHub Actions checks out the reviewed `main` revision.
2. The workflow creates one short-lived Railway Sandbox with `networkIsolation: PRIVATE`.
3. Railway resolves the generated `Postgres.READONLY_DATABASE_URL` and the existing Railway PostgreSQL CA into that Sandbox. The Sandbox creation code maps the generated URL to its internal `PRODUCTION_READONLY_DATABASE_URL` contract. The production URL and CA are not passed to the GitHub runner.
4. The script forces libpq connections into read-only transactions and uses TLS `verify-full`.
5. `pg_dump` creates a custom-format snapshot inside the private Sandbox.
6. A disposable PostgreSQL 18 server is initialized on loopback inside that same Sandbox. `pg_restore --exit-on-error` restores the archive into a new local database.
7. The script compares the source and restored database's PostgreSQL major version, Alembic revision, table/index/constraint/extension counts, and invalid-index/unvalidated-constraint counts.
8. It reports sanitized timings, byte counts, a dump SHA-256, and validation results. It does not upload the dump or any data-bearing artifact.
9. The runner destroys the entire Railway Sandbox in a `finally` block. If destruction cannot be confirmed, the workflow fails and the operator must inspect Railway Sandboxes before another run.

The archive and restored customer data exist only inside the short-lived private Sandbox. They are removed when it is destroyed. GitHub logs contain metadata and timings only, not the dump, DSN, CA, table contents, message content, contact details, or provider payloads.

## Required Railway configuration

The Railway read-only credential operation provisions these variables on the Postgres service:

- `READONLY_DATABASE_URL` — the generated read-only connection URL used by the Sandbox.
- `READONLY_POSTGRES_USER` and `READONLY_POSTGRES_PASSWORD` — generated credential components; do not expose them in logs or copy them into GitHub Actions secrets.
- Existing `agent-platform.DATABASE_SSL_ROOT_CERT_B64` — used for TLS verification.

The Sandbox code maps `Postgres.READONLY_DATABASE_URL` to `PRODUCTION_READONLY_DATABASE_URL`, which is the script's required input name. This is an in-Sandbox variable mapping, not a second credential and not a GitHub secret. Do not create or rotate credentials to satisfy the old variable name.

The database role must be a non-superuser without CREATEDB, CREATEROLE, REPLICATION, or BYPASSRLS. It must have sufficient SELECT privileges to dump the intended production database. The script rejects elevated role flags, forces `default_transaction_read_only=on`, checks `transaction_read_only=on`, and refuses connection strings that try to override its TLS parameters.

**Never substitute `Postgres.DATABASE_URL`, the application `DATABASE_URL`, or another writer credential.** If the generated read-only URL is missing or cannot read the full database, the workflow fails closed. It does not create or rotate credentials.

The source PostgreSQL major version is pinned to 18 for this rehearsal. A different production major version requires a reviewed image and compatibility change before use.

## Dispatch and expected result

Workflow: `.github/workflows/production-backup-restore-rehearsal.yml`

- Trigger: `workflow_dispatch` only.
- `authorize_backup_rehearsal`: default `false`; set to true only for the specific authorized read-only rehearsal.
- `expected_alembic_revision`: must be exactly `0029_single_worker_heartbeat`.
- GitHub `production` environment approval is a separate gate.
- The job uses the existing Railway workspace-token contract and explicit production project/environment IDs.
- Workflow concurrency prevents overlapping backup rehearsals.

A successful report includes UTC start time, source PostgreSQL version and database size, read-only role name, Alembic revision, table/index/constraint/extension counts, dump size and SHA-256, dump/restore/validation/total milliseconds, restored database size, and restore validation counts.

## Interpretation and limitations

A PASS demonstrates that a read-only logical dump completed and that the archive could be restored into a disposable PostgreSQL instance with the reported structural checks. It is evidence of logical dump/restore viability at that point in time; it is **not** a platform volume-backup ID, a Railway point-in-time recovery guarantee, or proof of a tested full infrastructure recovery.

The restore uses `--no-owner --no-acl`; role/global-object and privilege replay is explicitly reported as `NOT_TESTED`. This avoids exporting role password hashes or attempting to recreate production identities in the disposable database. Large objects are included by default in `pg_dump`. Extensions must be available in the pinned disposable PostgreSQL image or the restore fails.

The dump uses PostgreSQL's consistent snapshot semantics. It does not require stopping writers, but the runbook still requires a fresh, separately identified recovery point and a restore rehearsal before migration. This workflow is not a writer-quiescence check and does not prove that no provider calls are in flight.

The workflow does not retain the dump after Sandbox destruction. The report's SHA-256 identifies the temporary archive for the execution record but is not a durable backup artifact. For the migration runbook's durable recovery gate, retain a separately managed immutable backup/snapshot and record its ID, timestamp, database identity, and retention.

## Failure behavior

Any missing credential, wrong revision, weak TLS setting, elevated DB role, insufficient temporary disk, dump failure, restore failure, validation mismatch, timeout, or unconfirmed Sandbox destruction fails the run. There is no automatic retry. Inspect the failed run and Railway Sandbox inventory before deciding whether another run is safe.

A PASS does not authorize stopping services, running the production preflight, executing migration 0030, deploying/restarting services, changing queues, or resuming outreach. Each remains a separate approval and evidence gate.
