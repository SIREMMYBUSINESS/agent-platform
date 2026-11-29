"""Prevent overlapping occupied staff slots, including configured buffers."""

from alembic import context, op
import sqlalchemy as sa


revision = "0037_booking_slot_overlap_protection"
down_revision = "0036_nullable_event_log_conversation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # btree_gist supplies GiST equality operator classes for tenant/business text
    # and staff UUID keys used alongside the range-overlap operator.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")
    op.add_column(
        "appointment_slots",
        sa.Column("buffer_before_minutes", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "appointment_slots",
        sa.Column("buffer_after_minutes", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_appointment_slots_status",
        "appointment_slots",
        "status IN ('available', 'reserved', 'booked')",
    )
    op.create_check_constraint(
        "ck_appointment_slots_nonnegative_buffers",
        "appointment_slots",
        "buffer_before_minutes >= 0 AND buffer_after_minutes >= 0",
    )

    # This data preflight requires a live connection. Alembic offline mode
    # renders DDL only and has no bind on which to run the conflict query.
    if not context.is_offline_mode():
        bind = op.get_bind()
        conflict = bind.execute(sa.text("""
            SELECT 1
            FROM appointment_slots AS a
            JOIN appointment_slots AS b
              ON a.tenant_id = b.tenant_id
             AND a.business_id = b.business_id
             AND a.staff_id = b.staff_id
             AND a.id < b.id
            WHERE a.status IN ('reserved', 'booked')
              AND b.status IN ('reserved', 'booked')
              AND tsrange(
                    (a.starts_at AT TIME ZONE 'UTC') - a.buffer_before_minutes * INTERVAL '1 minute',
                    (a.ends_at AT TIME ZONE 'UTC') + a.buffer_after_minutes * INTERVAL '1 minute',
                    '[)'
                  )
                  && tsrange(
                    (b.starts_at AT TIME ZONE 'UTC') - b.buffer_before_minutes * INTERVAL '1 minute',
                    (b.ends_at AT TIME ZONE 'UTC') + b.buffer_after_minutes * INTERVAL '1 minute',
                    '[)'
                  )
            LIMIT 1
        """)).first()
        if conflict is not None:
            raise RuntimeError(
                "Cannot enable booking overlap protection: existing reserved/booked slots overlap. "
                "Resolve the conflicting reservations and retry the migration."
            )

    # timestamptz +/- interval is not IMMUTABLE because it depends on timezone
    # rules. Convert to UTC timestamp-without-time-zone first, then use tsrange.
    # This keeps the exclusion expression immutable and preserves absolute times.
    op.execute("""
        ALTER TABLE appointment_slots
        ADD CONSTRAINT ex_appointment_slots_no_staff_overlap
        EXCLUDE USING gist (
            tenant_id WITH =,
            business_id WITH =,
            staff_id WITH =,
            (tsrange(
                (starts_at AT TIME ZONE 'UTC') - buffer_before_minutes * INTERVAL '1 minute',
                (ends_at AT TIME ZONE 'UTC') + buffer_after_minutes * INTERVAL '1 minute',
                '[)'
            )) WITH &&
        )
        WHERE (status IN ('reserved', 'booked'))
    """)


def downgrade() -> None:
    op.execute(
        "ALTER TABLE appointment_slots "
        "DROP CONSTRAINT IF EXISTS ex_appointment_slots_no_staff_overlap"
    )
    op.drop_constraint("ck_appointment_slots_status", "appointment_slots", type_="check")
    op.drop_constraint(
        "ck_appointment_slots_nonnegative_buffers", "appointment_slots", type_="check"
    )
    op.drop_column("appointment_slots", "buffer_after_minutes")
    op.drop_column("appointment_slots", "buffer_before_minutes")
    # Keep btree_gist installed: it may be shared by other application constraints.
