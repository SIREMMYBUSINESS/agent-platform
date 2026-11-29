"""Add staff weekly availability, time off, and business holidays."""

from alembic import op
import sqlalchemy as sa


revision = "0038_staff_availability_and_holidays"
down_revision = "0037_booking_slot_overlap_protection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "staff",
        sa.Column(
            "schedule_mode",
            sa.String(length=32),
            nullable=False,
            server_default="inherit_business_hours",
        ),
    )
    op.create_check_constraint(
        "ck_staff_schedule_mode",
        "staff",
        "schedule_mode IN ('inherit_business_hours', 'custom')",
    )

    op.create_table(
        "staff_weekly_schedules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("business_id", sa.String(), nullable=False),
        sa.Column("staff_id", sa.Uuid(), nullable=False),
        sa.Column("weekday", sa.Integer(), nullable=False),
        sa.Column("opens_at", sa.Time(), nullable=False),
        sa.Column("closes_at", sa.Time(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_staff_weekly_schedules"),
        sa.UniqueConstraint(
            "tenant_id", "business_id", "staff_id", "weekday",
            name="uq_staff_weekly_schedules_staff_day",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "business_id", "staff_id"],
            ["staff.tenant_id", "staff.business_id", "staff.id"],
            name="fk_staff_weekly_schedules_staff",
        ),
        sa.CheckConstraint(
            "weekday >= 0 AND weekday <= 6",
            name="ck_staff_weekly_schedules_weekday",
        ),
        sa.CheckConstraint(
            "opens_at != closes_at",
            name="ck_staff_weekly_schedules_hours",
        ),
    )
    op.create_index(
        "ix_staff_weekly_schedules_scope",
        "staff_weekly_schedules",
        ["tenant_id", "business_id", "staff_id", "weekday", "active"],
    )

    op.create_table(
        "staff_time_off",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("business_id", sa.String(), nullable=False),
        sa.Column("staff_id", sa.Uuid(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_staff_time_off"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "business_id", "staff_id"],
            ["staff.tenant_id", "staff.business_id", "staff.id"],
            name="fk_staff_time_off_staff",
        ),
        sa.CheckConstraint("ends_at > starts_at", name="ck_staff_time_off_end_after_start"),
    )
    op.create_index(
        "ix_staff_time_off_scope_interval",
        "staff_time_off",
        ["tenant_id", "business_id", "staff_id", "starts_at", "ends_at"],
    )

    op.create_table(
        "business_holidays",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("business_id", sa.String(), nullable=False),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_business_holidays"),
        sa.UniqueConstraint(
            "tenant_id", "business_id", "holiday_date",
            name="uq_business_holidays_business_date",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_business_holidays_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "business_id"],
            ["businesses.tenant_id", "businesses.id"],
            name="fk_business_holidays_business",
        ),
    )
    op.create_index(
        "ix_business_holidays_scope_date_active",
        "business_holidays",
        ["tenant_id", "business_id", "holiday_date", "active"],
    )


def downgrade() -> None:
    op.drop_index("ix_business_holidays_scope_date_active", table_name="business_holidays")
    op.drop_table("business_holidays")
    op.drop_index("ix_staff_time_off_scope_interval", table_name="staff_time_off")
    op.drop_table("staff_time_off")
    op.drop_index("ix_staff_weekly_schedules_scope", table_name="staff_weekly_schedules")
    op.drop_table("staff_weekly_schedules")
    op.drop_constraint("ck_staff_schedule_mode", "staff", type_="check")
    op.drop_column("staff", "schedule_mode")
