"""Add bounded leases for outreach provider execution."""

from alembic import op
import sqlalchemy as sa


revision = "0044_outreach_delivery_leases"
down_revision = "0043_outreach_provider_outcomes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outreach_messages",
        sa.Column("delivery_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_outreach_messages_delivery_lease",
        "outreach_messages", ["status", "delivery_lease_expires_at"],
    )
    # Rows already sending at this upgrade get a lease measured from their
    # last durable update. The worker's next redelivery classifies them using
    # the call-start marker; it never blindly resends them.
    op.execute(sa.text("""
        UPDATE outreach_messages
        SET delivery_lease_expires_at = updated_at + INTERVAL '60 seconds'
        WHERE status = 'sending'
    """))


def downgrade() -> None:
    # Preserve at-most-once semantics if the lease column is rolled back.
    op.execute(sa.text("""
        UPDATE outreach_messages
        SET status = 'outcome_unknown',
            failure_reason = 'delivery_lease_downgraded_fail_closed'
        WHERE status = 'sending'
    """))
    op.execute(sa.text("""
        UPDATE outreach_delivery_attempts
        SET outcome = 'outcome_unknown',
            finished_at = COALESCE(finished_at, CURRENT_TIMESTAMP),
            error_code = 'delivery_lease_downgraded_fail_closed'
        WHERE outcome = 'claimed'
          AND message_id IN (
              SELECT id FROM outreach_messages WHERE status = 'outcome_unknown'
          )
    """))
    op.drop_index(
        "ix_outreach_messages_delivery_lease",
        table_name="outreach_messages",
    )
    op.drop_column("outreach_messages", "delivery_lease_expires_at")
