"""Create minimal tenant directory and assignment audit for control database."""

from alembic import op
import sqlalchemy as sa


revision = "control_0001_tenant_directory"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_database_assignments",
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("home_region_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("tenant_id", name="pk_tenant_database_assignments"),
        sa.CheckConstraint("status IN ('active', 'migrating', 'disabled')",
                         name="ck_tenant_database_assignments_status"),
    )
    op.create_index(
        "ix_tenant_database_assignments_region_status",
        "tenant_database_assignments", ["home_region_id", "status"],
    )
    op.create_table(
        "tenant_database_assignment_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("previous_home_region_id", sa.String(length=64), nullable=True),
        sa.Column("new_home_region_id", sa.String(length=64), nullable=False),
        sa.Column("previous_status", sa.String(length=16), nullable=True),
        sa.Column("new_status", sa.String(length=16), nullable=False),
        sa.Column("reason_code", sa.String(length=40), nullable=False),
        sa.Column("change_reference", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_tenant_database_assignment_audits"),
        sa.CheckConstraint("action IN ('assignment_provisioned')",
                         name="ck_tenant_database_assignment_audits_action"),
        sa.CheckConstraint("reason_code IN ('initial_provisioning')",
                         name="ck_tenant_database_assignment_audits_reason"),
    )
    op.create_index(
        "ix_tenant_database_assignment_audits_tenant_created",
        "tenant_database_assignment_audits", ["tenant_id", "created_at"],
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION reject_tenant_database_assignment_audit_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'tenant database assignment audit is append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_tenant_database_assignment_audit_append_only
        BEFORE UPDATE OR DELETE ON tenant_database_assignment_audits
        FOR EACH ROW
        EXECUTE FUNCTION reject_tenant_database_assignment_audit_mutation()
    """)
    op.execute("""
        CREATE TRIGGER trg_tenant_database_assignment_audit_no_truncate
        BEFORE TRUNCATE ON tenant_database_assignment_audits
        FOR EACH STATEMENT
        EXECUTE FUNCTION reject_tenant_database_assignment_audit_mutation()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_tenant_database_assignment_audit_append_only ON tenant_database_assignment_audits")
    op.execute("DROP TRIGGER IF EXISTS trg_tenant_database_assignment_audit_no_truncate ON tenant_database_assignment_audits")
    op.execute("DROP FUNCTION IF EXISTS reject_tenant_database_assignment_audit_mutation()")
    op.drop_index("ix_tenant_database_assignment_audits_tenant_created", table_name="tenant_database_assignment_audits")
    op.drop_table("tenant_database_assignment_audits")
    op.drop_index("ix_tenant_database_assignments_region_status", table_name="tenant_database_assignments")
    op.drop_table("tenant_database_assignments")
