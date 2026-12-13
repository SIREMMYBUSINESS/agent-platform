"""Add isolated, short-lived public demo chat persistence."""

from alembic import op
import sqlalchemy as sa

revision = "0045_public_demo_chat"
down_revision = "0044_outreach_delivery_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "public_demo_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(160), nullable=False),
        sa.Column("business_id", sa.String(160), nullable=False),
        sa.Column("visitor_token_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("turn_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_turn_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("turn_count >= 0 AND turn_count <= 12", name="ck_public_demo_sessions_turn_count"),
    )
    op.create_index("ix_public_demo_sessions_expiry", "public_demo_sessions", ["expires_at"])
    op.create_table(
        "public_demo_messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("public_demo_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("turn_number", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("body", sa.String(2000), nullable=False),
        sa.Column("reply_source", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("session_id", "turn_number", "role", name="uq_public_demo_messages_turn_role"),
        sa.CheckConstraint("role IN ('visitor', 'assistant')", name="ck_public_demo_messages_role"),
        sa.CheckConstraint("reply_source = 'scripted'", name="ck_public_demo_messages_source"),
    )
    op.create_index("ix_public_demo_messages_session_turn", "public_demo_messages", ["session_id", "turn_number"])
    op.create_table(
        "public_demo_rate_limits",
        sa.Column("scope_key", sa.String(64), primary_key=True),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False),
        sa.CheckConstraint("request_count >= 0", name="ck_public_demo_rate_count"),
    )


def downgrade() -> None:
    op.drop_table("public_demo_rate_limits")
    op.drop_index("ix_public_demo_messages_session_turn", table_name="public_demo_messages")
    op.drop_table("public_demo_messages")
    op.drop_index("ix_public_demo_sessions_expiry", table_name="public_demo_sessions")
    op.drop_table("public_demo_sessions")
