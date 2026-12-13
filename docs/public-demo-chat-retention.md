# Public demo chat retention operations

The public demo chat stores visitor messages only in the isolated `public_demo_*` tables. Sessions expire after 30 minutes. Expired sessions are deleted with their messages through the migration's `ON DELETE CASCADE` foreign key. Rate-limit buckets older than two hours are also removed.

## Cleanup command

The application image exposes a one-shot command:

```sh
python -m app.runtime_entry cleanup-public-demo
```

It runs both deletes in one database transaction and prints only deletion counts. It does not log visitor message content, create demo records, run migrations, or change feature flags.

## Required schedule before enabling the widget

Provision a dedicated Render Cron Job for the staging environment only, on the same reviewed application commit as the staging API:

- Runtime: Docker, using the repository's existing `Dockerfile` and repository root as build context.
- Command: `python -m app.runtime_entry cleanup-public-demo`.
- Schedule: `*/15 * * * *` (every 15 minutes, UTC).
- Environment: `ENVIRONMENT=staging`, the staging regional `DATABASE_URL`, and the existing staging `WORKSPACE_SESSION_DIGEST_KEY` (required by application settings; the cleanup command does not use the key).
- Do not configure `PUBLIC_DEMO_CHAT_ENABLED`, demo tenant/business IDs, or any production database credentials on this cron service.
- Restrict access to the staging database; do not attach the production Railway database.

The Cron Job is intentionally not created by this change. Create it only after this PR is reviewed and merged and the staging database binding has been independently verified. Until then, the opportunistic cleanup on session creation remains as a fallback, but it is not a dependable retention schedule during periods with no new visitors.

## Verification

- Unit tests cover the CORS origin union, browser preflight for the public demo origin, exact-origin validation, and both cleanup delete statements/cutoffs.
- After the Cron Job is separately provisioned, verify a successful run in Render logs and confirm expired session/message rows and old rate-limit buckets are removed. Do not enable the widget as part of that verification.
