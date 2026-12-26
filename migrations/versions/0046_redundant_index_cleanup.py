"""Remove non-unique indexes duplicated by existing unique constraints.

The unique constraints remain in place. PostgreSQL creates their backing indexes,
which cover the same leading columns as the redundant non-unique indexes.
Concurrent DDL keeps index removal from taking a blocking table lock.
"""

from alembic import op


revision = "0046_redundant_index_cleanup"
down_revision = "0045_public_demo_chat"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CONCURRENTLY cannot run inside a transaction block. Alembic's
    # autocommit_block commits the migration transaction around this DDL.
    with op.get_context().autocommit_block():
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS public.ix_businesses_tenant_id"
        )
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS public.ix_contact_channel_consents_lookup"
        )


def downgrade() -> None:
    # Restore the original non-unique indexes if this revision is rolled back.
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_businesses_tenant_id "
            "ON public.businesses (tenant_id, id)"
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_contact_channel_consents_lookup "
            "ON public.contact_channel_consents (tenant_id, business_id, contact_id, channel)"
        )
