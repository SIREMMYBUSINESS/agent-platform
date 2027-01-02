# Independent encrypted PostgreSQL backups

## Scope

`scripts/independent_backup.py` creates a PostgreSQL custom-format logical dump, streams it directly into age encryption, and publishes the encrypted object plus a JSON integrity manifest through rclone. It is provider-neutral: the repository does not select an object-storage vendor or contain provider credentials.

This is an implementation component, not production activation. No schedule, bucket, retention policy, credentials, GitHub secret, production DSN, or production workflow is provisioned by this change.

## Required runtime contract

Install compatible versions of PostgreSQL client tools, age, and rclone in the eventual isolated backup runner. Configure:

| Setting | Meaning |
| --- | --- |
| `BACKUP_DATABASE_URL_FILE` | Path to a mounted PostgreSQL connection URL file; must be a regular non-symlink file and use `sslmode=verify-full` or `verify-ca`. |
| `BACKUP_AGE_RECIPIENT` | age public recipient. Keep the matching private identity outside the backup runner where feasible. |
| `BACKUP_RCLONE_REMOTE` | Explicit rclone destination, for example `backup-remote:agent-platform/prod`. |
| `PG_DUMP_BIN`, `AGE_BIN`, `RCLONE_BIN` | Optional executable overrides. |

The database URL is supplied to libpq through the child process environment rather than command-line arguments. The utility does not print it. The dump is streamed from `pg_dump` to `age`; plaintext database content is not written to disk. Local encrypted output and manifest files are created with restrictive permissions in a private temporary directory.

## Publication protocol

1. Validate the database URL file, PostgreSQL scheme, and certificate-verified TLS mode.
2. Run `pg_dump --format=custom --no-owner --no-acl` and stream its output into age encryption.
3. Fail closed if either process fails or the encrypted output is empty.
4. Calculate SHA-256 and byte size over the encrypted artifact.
5. Upload the encrypted artifact first.
6. Upload the manifest second. The manifest is the completion marker and contains backup ID, timestamp, artifact name, format, encryption type, ciphertext digest, and byte size.

A failed manifest upload can leave an orphaned encrypted object; it must not be treated as a completed backup. The utility never deletes remote objects and does not implement retention. Configure storage-side versioning/object lock and lifecycle only after selecting a provider and separately reviewing its semantics and cost.

## Required next gates before production use

- Choose an independent storage provider and confirm its account, region, encryption, versioning/object-lock, lifecycle, access logging, and egress behavior.
- Create a dedicated least-privilege upload identity with no delete permission where supported; keep credentials in a secret manager, not in GitHub source or this repository.
- Define and approve RPO, RTO, retention, key custody, rotation, and break-glass access.
- Run on a private runner with production read-only database credentials and TLS verification. Do not reuse the application writer URL.
- Add a restore verifier that downloads a selected manifest/artifact, verifies SHA-256 before decryption, decrypts using a separately controlled recovery identity, and restores into a disposable isolated PostgreSQL instance.
- Rehearse recovery from an exact retained object and record measured recovery time and schema validation. A successful upload alone is not proof of recoverability.

## Safety boundary

This utility has no workflow schedule or production credentials. CI uses mocked subprocesses and synthetic bytes only. It does not connect to a database, create a backup, upload an object, modify Railway, or touch outreach queues/providers. Do not run it against production until the above gates and a separately authorized operational workflow are in place.
