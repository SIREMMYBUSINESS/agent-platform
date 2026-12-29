"""Persist provider call-start fences and ambiguous outreach outcomes."""

from alembic import context, op
import sqlalchemy as sa


revision = "0043_outreach_provider_outcomes"
down_revision = "0042_tenant_default_business"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
    # Pre-migration sending rows have no call-start evidence. Conservatively
    # classify them as ambiguous; never make them eligible for an automatic resend.
    if context.is_offline_mode():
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
        op.execute(sa.text(
            "UPDATE outreach_messages SET status = 'outcome_unknown', "
            "attempts = GREATEST(attempts, 1), "
            "failure_reason = 'legacy_sending_state_ambiguous' WHERE status = 'sending'"
        ))
        op.create_index("ix_outreach_messages_status", "outreach_messages", ["status"])
        op.create_index(
            "ix_outreach_delivery_attempts_scope_created",
            "outreach_delivery_attempts", ["tenant_id", "business_id", "created_at"],
        )
        return

    # Use set-based statements instead of materializing every legacy row and
    # issuing one INSERT per message. Build secondary indexes after the
    # backfill so PostgreSQL does not maintain them for every inserted or
    # status-updated row. DDL locks serialize outreach_messages writers;
    # rows committed after this revision are handled by 0044's lease backfill.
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
