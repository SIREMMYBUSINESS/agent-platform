"""Persist provider call-start fences and ambiguous outreach outcomes."""

from datetime import UTC, datetime
from uuid import uuid4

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
    op.create_index("ix_outreach_messages_status", "outreach_messages", ["status"])
    op.create_index(
        "ix_outreach_delivery_attempts_scope_created",
        "outreach_delivery_attempts", ["tenant_id", "business_id", "created_at"],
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
        return

    bind = op.get_bind()
    now = datetime.now(UTC)
    legacy_rows = list(bind.execute(sa.text("""
        SELECT id, tenant_id, business_id, attempts, updated_at
        FROM outreach_messages
        WHERE status = 'sending'
    """)).mappings())
    for row in legacy_rows:
        attempt_number = max(1, int(row["attempts"]))
        bind.execute(
            sa.text("""
                INSERT INTO outreach_delivery_attempts
                    (id, tenant_id, business_id, message_id, attempt_number,
                     call_started_at, finished_at, outcome, error_code, created_at)
                VALUES
                    (:id, :tenant_id, :business_id, :message_id, :attempt_number,
                     NULL, :finished_at, 'outcome_unknown',
                     'legacy_sending_state_ambiguous', :created_at)
            """),
            {
                "id": uuid4(), "tenant_id": row["tenant_id"],
                "business_id": row["business_id"], "message_id": row["id"],
                "attempt_number": attempt_number, "finished_at": now,
                "created_at": row["updated_at"] or now,
            },
        )
    bind.execute(sa.text("""
        UPDATE outreach_messages
        SET status = 'outcome_unknown',
            attempts = GREATEST(attempts, 1),
            failure_reason = 'legacy_sending_state_ambiguous',
            updated_at = :updated_at
        WHERE status = 'sending'
    """), {"updated_at": now})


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
