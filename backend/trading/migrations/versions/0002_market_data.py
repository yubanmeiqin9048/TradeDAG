"""
增加交易日历、历史日线缓存与来源状态。
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_market_data"
down_revision = "0001_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "calendar_cache",
        sa.Column("day", sa.String(), primary_key=True),
        sa.Column("is_trading_day", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("fetched_at", sa.String(), nullable=False),
    )
    op.create_table(
        "source_states",
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("last_attempt", sa.String()),
        sa.Column("last_success", sa.String()),
        sa.Column("error_code", sa.String()),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("conflict", sa.Boolean(), nullable=False),
    )

    op.create_table(
        "source_quota",
        sa.Column("day", sa.String(), primary_key=True),
        sa.Column("requests", sa.Integer(), nullable=False),
    )
    op.create_table(
        "history_cache",
        sa.Column("code", sa.String(), primary_key=True),
        sa.Column("day", sa.String(), primary_key=True),
        sa.Column("payload", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("fetched_at", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("history_cache")
    op.drop_table("source_quota")
    op.drop_table("source_states")
    op.drop_table("calendar_cache")
