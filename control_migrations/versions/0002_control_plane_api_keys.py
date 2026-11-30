"""Add tenant API-key hashes and grants to the isolated control database."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "control_0002_api_key_auth"
down_revision = "control_0001_tenant_directory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "control_plane_api_keys",
        sa.Column("id", sa.String(length=160), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_control_plane_api_keys"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_control_plane_api_keys_tenant_id"),
        sa.UniqueConstraint("key_hash", name="uq_control_plane_api_keys_hash"),
    )
    op.create_table(
        "control_plane_api_key_grants",
        sa.Column("principal_id", sa.String(length=160), nullable=False),
        sa.Column("tenant_id", sa.String(length=160), nullable=False),
        sa.Column("roles", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("principal_id", "tenant_id", name="pk_control_plane_api_key_grants"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["control_plane_api_keys.tenant_id", "control_plane_api_keys.id"],
            name="fk_control_plane_api_key_grants_key",
        ),
    )


def downgrade() -> None:
    op.drop_table("control_plane_api_key_grants")
    op.drop_table("control_plane_api_keys")
