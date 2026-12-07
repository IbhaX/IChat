"""Add cost-aware subscription metering."""

import sqlalchemy as sa
from alembic import op

revision = "0009_usage_cost_caps"
down_revision = "0008_roleplay_tools"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Idempotent because some installations bootstrap ORM tables before
    # Alembic has a version table.
    op.execute(
        "ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS "
        "cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0"
    )
    # Conservatively account for historical metered tokens as well.
    op.execute(
        "UPDATE usage_events SET cost_usd = "
        "(COALESCE(tokens_in, 0) * 0.50 + COALESCE(tokens_out, 0) * 2.00) / 1000000.0 "
        "WHERE cost_usd = 0 AND (COALESCE(tokens_in, 0) > 0 OR COALESCE(tokens_out, 0) > 0)"
    )


def downgrade() -> None:
    op.drop_column("usage_events", "cost_usd")
