"""Persist per-call transcription consent and idempotent inbound CRM capture."""
from alembic import op
import sqlalchemy as sa


revision = "0039_voice_transcription_consent_and_call_capture"
down_revision = "0038_staff_availability_and_holidays"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "voice_transcription_consents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("business_id", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False, server_default="twilio"),
        sa.Column("call_sid", sa.String(length=64), nullable=False),
        sa.Column("caller_phone", sa.String(length=16), nullable=True),
        sa.Column("disclosure_version", sa.String(length=64), nullable=False, server_default="voice-transcription-v2"),
        sa.Column("disclosure_text", sa.String(length=500), nullable=False),
        sa.Column("purpose", sa.String(length=160), nullable=False, server_default="live transcription for receptionist intake and follow-up"),
        sa.Column("retention_policy", sa.String(length=160), nullable=False, server_default="delete transcript no later than 30 days after the call"),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("transcription_permitted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("disclosure_delivered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_voice_transcription_consents"),
        sa.UniqueConstraint("provider", "call_sid", name="uq_voice_transcription_consent_call"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_voice_transcription_consents_tenant"),
        sa.ForeignKeyConstraint(["tenant_id", "business_id"], ["businesses.tenant_id", "businesses.id"], name="fk_voice_transcription_consents_business"),
        sa.CheckConstraint("provider = 'twilio'", name="ck_voice_transcription_consents_provider"),
        sa.CheckConstraint("outcome IN ('accepted', 'declined', 'unanswered')", name="ck_voice_transcription_consents_outcome"),
        sa.CheckConstraint("transcription_permitted = (outcome = 'accepted')", name="ck_voice_transcription_consents_permission"),
        sa.CheckConstraint("(outcome = 'unanswered' AND acknowledged_at IS NULL) OR (outcome IN ('accepted', 'declined') AND acknowledged_at IS NOT NULL)", name="ck_voice_transcription_consents_acknowledgement"),
    )
    op.create_index(
        "ix_voice_transcription_consents_scope", "voice_transcription_consents",
        ["tenant_id", "business_id", "call_sid"],
    )

    op.create_table(
        "voice_call_captures",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("business_id", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False, server_default="twilio"),
        sa.Column("call_sid", sa.String(length=64), nullable=False),
        sa.Column("caller_phone", sa.String(length=16), nullable=False),
        sa.Column("contact_id", sa.String(length=160), nullable=True),
        sa.Column("lead_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_voice_call_captures"),
        sa.UniqueConstraint("provider", "call_sid", name="uq_voice_call_capture_call"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_voice_call_captures_tenant"),
        sa.ForeignKeyConstraint(["tenant_id", "business_id"], ["businesses.tenant_id", "businesses.id"], name="fk_voice_call_captures_business"),
        sa.ForeignKeyConstraint(["tenant_id", "contact_id", "business_id"], ["contacts.tenant_id", "contacts.id", "contacts.business_id"], name="fk_voice_call_captures_contact"),
        sa.ForeignKeyConstraint(["tenant_id", "business_id", "lead_id"], ["leads.tenant_id", "leads.business_id", "leads.id"], name="fk_voice_call_captures_lead"),
        sa.CheckConstraint("provider = 'twilio'", name="ck_voice_call_captures_provider"),
    )
    op.create_index(
        "ix_voice_call_captures_scope_created", "voice_call_captures",
        ["tenant_id", "business_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_voice_call_captures_scope_created", table_name="voice_call_captures")
    op.drop_table("voice_call_captures")
    op.drop_index("ix_voice_transcription_consents_scope", table_name="voice_transcription_consents")
    op.drop_table("voice_transcription_consents")
