"""Create append-only audit for additive control-plane role grants."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "ctrl_0004_grant_change_audit"
down_revision = "ctrl_0003_copy_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "control_plane_grant_change_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("principal_id", sa.String(length=160), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("previous_roles", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("resulting_roles", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("change_reference", sa.String(length=80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_control_plane_grant_change_audits"),
        sa.CheckConstraint("action IN ('role_added')", name="ck_control_plane_grant_change_audits_action"),
        sa.CheckConstraint("role = 'lead_writer'", name="ck_control_plane_grant_change_audits_role"),
    )
    op.create_index(
        "ix_control_plane_grant_change_audits_tenant_created",
        "control_plane_grant_change_audits", ["tenant_id", "created_at"],
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION reject_control_plane_grant_change_audit_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'control-plane grant change audit is append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_control_plane_grant_change_audit_append_only
        BEFORE UPDATE OR DELETE ON control_plane_grant_change_audits
        FOR EACH ROW EXECUTE FUNCTION reject_control_plane_grant_change_audit_mutation()
    """)
    op.execute("""
        CREATE TRIGGER trg_control_plane_grant_change_audit_no_truncate
        BEFORE TRUNCATE ON control_plane_grant_change_audits
        FOR EACH STATEMENT EXECUTE FUNCTION reject_control_plane_grant_change_audit_mutation()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_control_plane_grant_change_audit_append_only ON control_plane_grant_change_audits")
    op.execute("DROP TRIGGER IF EXISTS trg_control_plane_grant_change_audit_no_truncate ON control_plane_grant_change_audits")
    op.execute("DROP FUNCTION IF EXISTS reject_control_plane_grant_change_audit_mutation()")
    op.drop_index("ix_control_plane_grant_change_audits_tenant_created", table_name="control_plane_grant_change_audits")
    op.drop_table("control_plane_grant_change_audits")
