# Migration failure-injection test plan (0029 → 0046)

## Scope

This is a test-only safety track. It must remain isolated from the production
migration executor and must not add Railway/Neon credentials, deployment
permissions, service restarts, or provider-send behavior.

The fast contract suite pins current migration safety properties for:

- **0043:** idempotent metadata setup, atomic attempt-ledger insert plus
  `sending → outcome_unknown` transition, and invalid concurrent-index rebuild.
- **0044:** lease backfill for rows that remain `sending`; no provider action.
- **0037:** existing-overlap preflight before the GiST exclusion constraint.
- **0046:** concurrent removal of redundant indexes without dropping unique
  constraints.
- **Whole chain:** ordered, one-revision-at-a-time application with exception
  propagation; no catch-and-continue.

## Required disposable-PostgreSQL fault-injection follow-up

The fast tests are necessary but not sufficient. Integration tests must run only
against an ephemeral PostgreSQL service and add deterministic failure points:

1. **0043 interruption matrix**
   - Fail after metadata commit but before backfill.
   - Fail after attempt insert but before message update; both backfill writes
     must roll back.
   - Fail after backfill commit and before either concurrent index completes.
   - Leave an invalid concurrent index and prove retry drops/rebuilds it.
   - Assert Alembic remains at 0042 until completion; verify one attempt per
     message and no automatic resend of `outcome_unknown`.

2. **0044 lease and locking**
   - Race two claimers against the same eligible row; at most one claim wins.
   - Exercise lease expiry and stale-worker completion.
   - Inject failure during lease-index creation/backfill and assert rollback and
     Alembic revision consistency.
   - Prove ambiguous provider-call-start state cannot be reclaimed for a send.

3. **0037 booking overlap**
   - Seed pre-existing overlapping occupied slots and prove migration fails
     before installing the exclusion constraint.
   - Retry after resolving the conflict.
   - Race concurrent overlapping inserts and assert one fails with exclusion
     violation SQLSTATE 23P01; adjacent half-open intervals remain valid.

4. **0046 index integrity**
   - Verify target index table, ordered columns, uniqueness, predicate, and
     validity before destructive DDL.
   - Inject missing, invalid, and same-name/wrong-definition indexes.
   - Fail between concurrent drops and prove rerun is safe and unique backing
     indexes remain intact.

5. **Whole-chain failure matrix**
   - For every target in `TARGETS` (0030–0046), inject failure during that
     revision after applying its parent.
   - Assert Alembic remains exactly at the parent and no later migration's
     sentinel object exists.
   - Retry without injection and prove the chain reaches the requested target.

## Acceptance gates

- PostgreSQL 18 disposable service only; reject non-local DSNs in test scripts.
- Each test asserts Alembic revision and relevant schema/data invariants.
- Tests are deterministic, bounded, and safe to rerun.
- No test can call a real outreach provider or touch production/staging.
- CI has no Railway, Render, Neon, Twilio, or production secrets.
- A passing CI run is test evidence only, not production migration approval.

## Deliberate limitation of this first commit

The fast suite checks migration contracts and fail-fast orchestration. It does
**not** claim the full PostgreSQL interruption matrix is already implemented.
Those integration cases remain explicit PR work items and must be added before
this PR is considered ready for review.


## Disposable PostgreSQL implementation in this follow-up

The PostgreSQL integration suite adds executable cases for:

- **0044 lease recovery race:** two recovery sweeps contend for one expired lease; exactly one retry task and one `not_started` attempt must persist. A stale worker completion using the old `sending` compare-and-set must be rejected.
- **0037 overlap preflight:** seed an existing occupied overlap at 0036, prove 0037 fails without advancing Alembic or leaving its added columns behind, repair the conflicting row, and retry. Adjacent half-open intervals must commit; an overlapping insert must return SQLSTATE `23P01`.
- **0046 partial interruption:** simulate process loss after the first `DROP INDEX CONCURRENTLY`, rerun 0046, and prove both redundant indexes are absent while the corresponding unique constraints remain.
- **Whole chain:** for each revision 0030–0046, inject an exception immediately before Alembic advances `alembic_version`. Assert the recorded revision remains at its parent, then retry that exact revision and assert it advances successfully. The runner advances one revision per invocation, so no later revision is executed after the injected failure.

These tests run in the PostgreSQL 18 GitHub Actions service against a database explicitly named `migration_chain_rehearsal_test`; the integration fixture creates a unique temporary schema and drops it during teardown. No Railway, Neon, Render, Twilio, production, or staging credentials are present in the workflow.

The tests deliberately simulate durable interruption boundaries rather than killing the GitHub runner process. The 0046 case reproduces the persistent partial-index state; the whole-chain case fails the Alembic revision-advance statement after the migration body has run, exercising rollback for transactional revisions and retry idempotency for revisions that use autocommit DDL.
