"""Audit additive transfers of API-key hashes and grants into control storage."""

from alembic import op
import sqlalchemy as sa


revision = "control_0003_credential_copy_audit"
down_revision = "control_0002_api_key_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "control_plane_credential_copy_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("operation", sa.String(length=40), nullable=False),
        sa.Column("keys_copied", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("grants_copied", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("change_reference", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_control_plane_credential_copy_audits"),
        sa.CheckConstraint("operation IN ('api_key_hash_copy')",
                         name="ck_control_plane_credential_copy_audits_operation"),
        sa.CheckConstraint("keys_copied >= 0 AND grants_copied >= 0",
                         name="ck_control_plane_credential_copy_audits_counts"),
    )
    op.create_index(
        "ix_control_plane_credential_copy_audits_tenant_created",
        "control_plane_credential_copy_audits", ["tenant_id", "created_at"],
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION reject_control_plane_credential_copy_audit_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'control-plane credential copy audit is append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_control_plane_credential_copy_audit_append_only
        BEFORE UPDATE OR DELETE ON control_plane_credential_copy_audits
        FOR EACH ROW
        EXECUTE FUNCTION reject_control_plane_credential_copy_audit_mutation()
    """)
    op.execute("""
        CREATE TRIGGER trg_control_plane_credential_copy_audit_no_truncate
        BEFORE TRUNCATE ON control_plane_credential_copy_audits
        FOR EACH STATEMENT
        EXECUTE FUNCTION reject_control_plane_credential_copy_audit_mutation()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_control_plane_credential_copy_audit_append_only ON control_plane_credential_copy_audits")
    op.execute("DROP TRIGGER IF EXISTS trg_control_plane_credential_copy_audit_no_truncate ON control_plane_credential_copy_audits")
    op.execute("DROP FUNCTION IF EXISTS reject_control_plane_credential_copy_audit_mutation()")
    op.drop_index("ix_control_plane_credential_copy_audits_tenant_created", table_name="control_plane_credential_copy_audits")
    op.drop_table("control_plane_credential_copy_audits")
