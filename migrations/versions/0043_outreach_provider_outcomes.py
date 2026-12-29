"""Persist provider call-start fences and ambiguous outreach outcomes."""

import os

from alembic import context, op
import sqlalchemy as sa


revision = "0043_outreach_provider_outcomes"
down_revision = "0042_tenant_default_business"
branch_labels = None
depends_on = None


def _record_phase(phase: str, event: str) -> None:
    """Emit deterministic rehearsal telemetry only when explicitly enabled."""
    if os.environ.get("AGENT_PLATFORM_0043_REHEARSAL_TELEMETRY") != "1":
        return
    op.execute(sa.text("SELECT pg_stat_clear_snapshot()"))
    op.execute(sa.text("""
        SELECT pg_notify(
            '0043_rehearsal_phase',
            json_build_object(
                'phase', :phase,
                'event', :event,
                'attempt', :attempt,
                'timestamp', extract(epoch FROM clock_timestamp()),
                'wal_bytes', (SELECT wal_bytes FROM pg_stat_wal),
                'wal_lsn', pg_current_wal_insert_lsn()::text,
                'backend_pid', pg_backend_pid(),
                'application_name', current_setting('application_name')
            )::text
        )
    """).bindparams(
        phase=phase,
        event=event,
        attempt=os.environ.get("AGENT_PLATFORM_0043_REHEARSAL_ATTEMPT", "unlabeled"),
    ))


def _assert_no_access_exclusive_lock(phase: str) -> None:
    """Check the migration backend's held relation locks while its transaction is open."""
    held = op.get_bind().execute(sa.text("""
        SELECT EXISTS (
            SELECT 1
            FROM pg_locks
            WHERE relation = 'outreach_messages'::regclass
              AND mode = 'AccessExclusiveLock'
              AND granted
        )
    """)).scalar_one()
    if held:
        raise RuntimeError(
            f"0043 phase {phase} retained ACCESS EXCLUSIVE on outreach_messages"
        )


def _upgrade_offline() -> None:
    """Keep deterministic offline SQL generation for migration review."""
    op.add_column(
        "outreach_messages",
        sa.Column("provider_call_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_constraint("ck_outreach_messages_status", "outreach_messages", type_="check")
    op.create_check_constraint(
        "ck_outreach_messages_status",
        "outreach_messages",
        "status IN ('scheduled', 'sending', 'sent', 'delivered', 'failed', 'outcome_unknown', 'dry_run')",
    )
    op.create_table(
        "outreach_delivery_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("business_id", sa.String(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("call_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=24), nullable=False, server_default="claimed"),
        sa.Column("provider_message_id", sa.String(length=160), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("retry_after_seconds", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_outreach_delivery_attempts"),
        sa.UniqueConstraint("message_id", "attempt_number", name="uq_outreach_delivery_attempts_number"),
        sa.ForeignKeyConstraint(
            ["message_id"], ["outreach_messages.id"],
            name="fk_outreach_delivery_attempts_message", ondelete="CASCADE",
        ),
        sa.CheckConstraint("attempt_number >= 1", name="ck_outreach_delivery_attempts_number"),
        sa.CheckConstraint(
            "outcome IN ('claimed', 'accepted', 'definite_failure', 'retryable', 'outcome_unknown', 'not_started')",
            name="ck_outreach_delivery_attempts_outcome",
        ),
    )
    op.execute(sa.text("""
        INSERT INTO outreach_delivery_attempts
            (id, tenant_id, business_id, message_id, attempt_number,
             call_started_at, finished_at, outcome, error_code, created_at)
        SELECT gen_random_uuid(), tenant_id, business_id, id,
               GREATEST(attempts, 1), NULL, updated_at, 'outcome_unknown',
               'legacy_sending_state_ambiguous', created_at
        FROM outreach_messages
        WHERE status = 'sending'
    """))
    op.execute(sa.text("""
        UPDATE outreach_messages
        SET status = 'outcome_unknown',
            attempts = GREATEST(attempts, 1),
            failure_reason = 'legacy_sending_state_ambiguous',
            updated_at = CURRENT_TIMESTAMP
        WHERE status = 'sending'
    """))
    op.create_index("ix_outreach_messages_status", "outreach_messages", ["status"])
    op.create_index(
        "ix_outreach_delivery_attempts_scope_created",
        "outreach_delivery_attempts", ["tenant_id", "business_id", "created_at"],
    )


def upgrade() -> None:
    if context.is_offline_mode():
        _upgrade_offline()
        return

    # Phase 1: short metadata transaction. These operations are deliberately
    # idempotent because the autocommit block below commits this phase before
    # the backfill; a process crash must be safe to retry from revision 0042.
    op.execute(sa.text("SET application_name = '0043:metadata'"))
    _record_phase("metadata", "start")
    op.execute(sa.text("""
        ALTER TABLE outreach_messages
        ADD COLUMN IF NOT EXISTS provider_call_started_at TIMESTAMPTZ
    """))
    op.execute(sa.text("""
        DO $migration$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conrelid = 'outreach_messages'::regclass
                  AND conname = 'ck_outreach_messages_status'
                  AND convalidated
                  AND pg_get_constraintdef(oid) ILIKE '%outcome_unknown%'
            ) THEN
                ALTER TABLE outreach_messages
                    DROP CONSTRAINT IF EXISTS ck_outreach_messages_status;
                ALTER TABLE outreach_messages
                    ADD CONSTRAINT ck_outreach_messages_status
                    CHECK (status IN (
                        'scheduled', 'sending', 'sent', 'delivered', 'failed',
                        'outcome_unknown', 'dry_run'
                    )) NOT VALID;
            END IF;
        END;
        $migration$;
    """))
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS outreach_delivery_attempts (
            id UUID NOT NULL,
            tenant_id VARCHAR NOT NULL,
            business_id VARCHAR NOT NULL,
            message_id UUID NOT NULL,
            attempt_number INTEGER NOT NULL,
            call_started_at TIMESTAMPTZ NULL,
            finished_at TIMESTAMPTZ NULL,
            outcome VARCHAR(24) NOT NULL DEFAULT 'claimed',
            provider_message_id VARCHAR(160) NULL,
            http_status INTEGER NULL,
            error_code VARCHAR(80) NULL,
            retry_after_seconds INTEGER NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_outreach_delivery_attempts PRIMARY KEY (id),
            CONSTRAINT uq_outreach_delivery_attempts_number UNIQUE (message_id, attempt_number),
            CONSTRAINT fk_outreach_delivery_attempts_message
                FOREIGN KEY (message_id) REFERENCES outreach_messages (id) ON DELETE CASCADE,
            CONSTRAINT ck_outreach_delivery_attempts_number CHECK (attempt_number >= 1),
            CONSTRAINT ck_outreach_delivery_attempts_outcome CHECK (
                outcome IN (
                    'claimed', 'accepted', 'definite_failure', 'retryable',
                    'outcome_unknown', 'not_started'
                )
            )
        )
    """))
    # Alembic's autocommit_block commits the metadata phase and runs the
    # following work outside the enclosing revision transaction. The
    # backfill itself is an explicit REPEATABLE READ transaction: INSERT and
    # UPDATE see the same snapshot, so a producer row cannot be updated to
    # outcome_unknown without its attempt ledger. Inserts after that snapshot
    # remain sending and are leased by revision 0044.
    #
    # Each phase is restart-safe:
    # - a failed backfill transaction rolls back both statements;
    # - a committed backfill is idempotent because no legacy rows remain
    #   sending and the unique attempt key prevents duplicate ledger rows;
    # - concurrent index creation is IF NOT EXISTS and can be retried.
    with op.get_context().autocommit_block():
        # The autocommit block commits metadata before this marker, so its
        # end boundary includes the actual DDL commit rather than stopping
        # immediately before it.
        _record_phase("metadata", "end")
        # Validate separately so the table scan does not retain the metadata
        # phase's ACCESS EXCLUSIVE lock. VALIDATE CONSTRAINT permits ordinary
        # concurrent INSERT/UPDATE/DELETE activity.
        op.execute(sa.text("SET application_name = '0043:constraint_validate'"))
        _record_phase("constraint_validate", "start")
        # Keep the validation lock until the independent in-transaction lock
        # assertion has inspected its exact mode.
        op.execute(sa.text("BEGIN"))
        op.execute(sa.text("""
            ALTER TABLE outreach_messages
            VALIDATE CONSTRAINT ck_outreach_messages_status
        """))
        _assert_no_access_exclusive_lock("constraint_validate")
        _record_phase("constraint_validate", "end")
        op.execute(sa.text("COMMIT"))

        op.execute(sa.text("SET application_name = '0043:backfill_insert'"))
        _record_phase("backfill_insert", "start")
        op.execute(sa.text("BEGIN ISOLATION LEVEL REPEATABLE READ"))
        if os.environ.get("AGENT_PLATFORM_0043_REHEARSAL_PRODUCER_BARRIER") == "1":
            # Establish the repeatable-read snapshot first, then hold the
            # migration in a visible test-only phase so synthetic producers
            # can commit rows after the snapshot but before the backfill scan.
            op.execute(sa.text(
                "SELECT 1 FROM outreach_messages LIMIT 1"
            ))
            op.execute(sa.text(
                "SET LOCAL application_name = '0043:backfill_snapshot_hold'"
            ))
            op.execute(sa.text("SELECT pg_sleep(0.1)"))
            op.execute(sa.text(
                "SET LOCAL application_name = '0043:backfill_insert'"
            ))
        op.execute(sa.text("""
            INSERT INTO outreach_delivery_attempts
                (id, tenant_id, business_id, message_id, attempt_number,
                 call_started_at, finished_at, outcome, error_code, created_at)
            SELECT gen_random_uuid(), tenant_id, business_id, id,
                   GREATEST(attempts, 1), NULL, CURRENT_TIMESTAMP,
                   'outcome_unknown', 'legacy_sending_state_ambiguous',
                   COALESCE(updated_at, CURRENT_TIMESTAMP)
            FROM outreach_messages
            WHERE status = 'sending'
            ON CONFLICT (message_id, attempt_number) DO NOTHING
        """))
        _assert_no_access_exclusive_lock("backfill_insert")
        _record_phase("backfill_insert", "end")
        op.execute(sa.text("SET LOCAL application_name = '0043:backfill_update'"))
        _record_phase("backfill_update", "start")
        op.execute(sa.text("""
            UPDATE outreach_messages
            SET status = 'outcome_unknown',
                attempts = GREATEST(attempts, 1),
                failure_reason = 'legacy_sending_state_ambiguous',
                updated_at = CURRENT_TIMESTAMP
            WHERE status = 'sending'
        """))
        _assert_no_access_exclusive_lock("backfill_update")
        _record_phase("backfill_update", "end")
        op.execute(sa.text("COMMIT"))

        op.execute(sa.text("SET application_name = '0043:index_messages'"))
        _record_phase("index_messages", "start")
        invalid_message_index = op.get_bind().execute(sa.text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_index
                WHERE indexrelid = to_regclass('public.ix_outreach_messages_status')
                  AND NOT indisvalid
            )
        """)).scalar_one()
        if invalid_message_index:
            op.execute(sa.text(
                "DROP INDEX CONCURRENTLY IF EXISTS ix_outreach_messages_status"
            ))
        op.execute(sa.text("""
            CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_outreach_messages_status
            ON outreach_messages (status)
        """))
        _record_phase("index_messages", "end")
        op.execute(sa.text("SET application_name = '0043:index_attempts'"))
        _record_phase("index_attempts", "start")
        invalid_attempt_index = op.get_bind().execute(sa.text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_index
                WHERE indexrelid = to_regclass('public.ix_outreach_delivery_attempts_scope_created')
                  AND NOT indisvalid
            )
        """)).scalar_one()
        if invalid_attempt_index:
            op.execute(sa.text(
                "DROP INDEX CONCURRENTLY IF EXISTS ix_outreach_delivery_attempts_scope_created"
            ))
        op.execute(sa.text("""
            CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_outreach_delivery_attempts_scope_created
            ON outreach_delivery_attempts (tenant_id, business_id, created_at)
        """))
        _record_phase("index_attempts", "end")
        op.execute(sa.text("RESET application_name"))


def downgrade() -> None:
    # Downgrade must remain fail-closed: ambiguous rows become failed, never sending.
    op.execute(sa.text("""
        UPDATE outreach_messages
        SET status = 'failed',
            failure_reason = 'outcome_unknown_downgraded_fail_closed'
        WHERE status = 'outcome_unknown'
    """))
    op.drop_index("ix_outreach_messages_status", table_name="outreach_messages")
    op.drop_index(
        "ix_outreach_delivery_attempts_scope_created",
        table_name="outreach_delivery_attempts",
    )
    op.drop_table("outreach_delivery_attempts")
    op.drop_constraint("ck_outreach_messages_status", "outreach_messages", type_="check")
    op.create_check_constraint(
        "ck_outreach_messages_status",
        "outreach_messages",
        "status IN ('scheduled', 'sending', 'sent', 'delivered', 'failed', 'dry_run')",
    )
    op.drop_column("outreach_messages", "provider_call_started_at")
