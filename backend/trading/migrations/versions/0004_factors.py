"""
保存筛选轮次、固定配置及逐项因子解释。
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_factors"
down_revision = "0003_pools"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "screening_rounds",
        sa.Column("operation_id", sa.String(), primary_key=True),
        sa.Column("pool_id", sa.String(), nullable=False),
        sa.Column("batch_id", sa.String(), nullable=False),
        sa.Column("trading_date", sa.String(), nullable=False),
        sa.Column("configuration_version", sa.Integer(), nullable=False),
        sa.Column("configuration_snapshot", sa.String(), nullable=False),
        sa.Column("results", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("screening_rounds")
