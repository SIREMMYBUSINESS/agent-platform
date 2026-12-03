"""Add tenant default business and backfill unambiguous tenant scopes."""

import logging

from alembic import context, op
import sqlalchemy as sa


revision = "0042_tenant_default_business"
down_revision = "0041_tenant_directory_audit"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    op.add_column("tenants", sa.Column("default_business_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_tenants_default_business",
        "tenants",
        "businesses",
        ["id", "default_business_id"],
        ["tenant_id", "id"],
    )

    if context.is_offline_mode():
        # Offline SQL generation cannot inspect tenant rows. Emit the same
        # single-business-only update as SQL for operators to run on-region.
        op.execute(sa.text("""
            UPDATE tenants AS tenant
            SET default_business_id = (
                SELECT MIN(business.id)
                FROM businesses AS business
                WHERE business.tenant_id = tenant.id
            )
            WHERE tenant.default_business_id IS NULL
              AND 1 = (
                SELECT COUNT(*)
                FROM businesses AS business
                WHERE business.tenant_id = tenant.id
              )
        """))
        return

    _backfill_defaults(op.get_bind())


def _backfill_defaults(bind) -> None:
    """Assign only unambiguous defaults and emit one operator-readable line per tenant."""
    rows = list(bind.execute(sa.text("""
        SELECT tenant.id AS tenant_id,
               tenant.default_business_id AS current_default_business_id,
               COUNT(business.id) AS business_count,
               MIN(business.id) AS only_business_id
        FROM tenants AS tenant
        LEFT JOIN businesses AS business ON business.tenant_id = tenant.id
        GROUP BY tenant.id, tenant.default_business_id
        ORDER BY tenant.id
    """)).mappings())

    for row in rows:
        count = int(row["business_count"])
        existing_default = row["current_default_business_id"]
        chosen_default = None
        if existing_default:
            outcome = "preserved_existing_default"
        elif count == 1:
            chosen_default = row["only_business_id"]
            bind.execute(
                sa.text("UPDATE tenants SET default_business_id = :business_id WHERE id = :tenant_id AND default_business_id IS NULL"),
                {"business_id": chosen_default, "tenant_id": row["tenant_id"]},
            )
            outcome = "defaulted_single_business"
        elif count == 0:
            outcome = "no_business_unset"
        else:
            outcome = "multiple_businesses_unset"

        logger.info(
            "tenant_default_business_backfill tenant_id=%s business_count=%s default_business_id=%s outcome=%s",
            row["tenant_id"], count, chosen_default or existing_default or "<unset>", outcome,
        )


def downgrade() -> None:
    op.drop_constraint("fk_tenants_default_business", "tenants", type_="foreignkey")
    op.drop_column("tenants", "default_business_id")
