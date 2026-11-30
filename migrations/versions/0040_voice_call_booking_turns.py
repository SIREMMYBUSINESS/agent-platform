"""Persist consent-gated, idempotent voice booking turn outcomes."""
from alembic import op
import sqlalchemy as sa


revision = "0040_voice_call_booking_turns"
down_revision = "0039_voice_transcription_consent_and_call_capture"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "voice_call_turns",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("business_id", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False, server_default="twilio"),
        sa.Column("call_sid", sa.String(length=64), nullable=False),
        sa.Column("turn_index", sa.Integer(), nullable=False),
        sa.Column("input_digest", sa.String(length=64), nullable=False),
        sa.Column("intent", sa.String(length=40), nullable=False),
        sa.Column("handled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("response_text", sa.Text(), nullable=True),
        sa.Column("workflow_state", sa.String(length=80), nullable=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("appointment_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_voice_call_turns"),
        sa.UniqueConstraint("provider", "call_sid", "turn_index", name="uq_voice_call_turn_index"),
        sa.ForeignKeyConstraint(
            ["provider", "call_sid"], ["voice_call_captures.provider", "voice_call_captures.call_sid"],
            name="fk_voice_call_turns_capture",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_voice_call_turns_tenant"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "business_id"], ["businesses.tenant_id", "businesses.id"],
            name="fk_voice_call_turns_business",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"], ["conversations.tenant_id", "conversations.id"],
            name="fk_voice_call_turns_conversation",
        ),
        sa.ForeignKeyConstraint(
            ["appointment_id"], ["appointments.id"],
            name="fk_voice_call_turns_appointment",
        ),
        sa.CheckConstraint("provider = 'twilio'", name="ck_voice_call_turns_provider"),
        sa.CheckConstraint("turn_index >= 1 AND turn_index <= 100", name="ck_voice_call_turns_index"),
        sa.CheckConstraint("length(input_digest) = 64", name="ck_voice_call_turns_digest"),
    )
    op.create_index(
        "ix_voice_call_turns_scope", "voice_call_turns",
        ["tenant_id", "business_id", "call_sid"],
    )


def downgrade() -> None:
    op.drop_index("ix_voice_call_turns_scope", table_name="voice_call_turns")
    op.drop_table("voice_call_turns")
