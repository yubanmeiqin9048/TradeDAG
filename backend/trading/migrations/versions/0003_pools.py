"""
增加股池配置版本、每日完整批次及任务配置快照。
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_pools"
down_revision = "0002_market_data"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("configuration_snapshot", "requested_date", "batch_id"):
        op.add_column("tasks", sa.Column(name, sa.String(), nullable=True))
    op.create_table(
        "pools",
        sa.Column("pool_id", sa.String(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("configuration", sa.String(), nullable=False),
        sa.Column("saved_at", sa.String(), nullable=False),
    )
    op.create_table(
        "pool_configuration_versions",
        sa.Column("pool_id", sa.String(), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("configuration", sa.String(), nullable=False),
        sa.Column("saved_at", sa.String(), nullable=False),
    )
    op.create_table(
        "pool_batches",
        sa.Column("pool_id", sa.String(), primary_key=True),
        sa.Column("trading_date", sa.String(), primary_key=True),
        sa.Column("batch_id", sa.String(), unique=True, nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("configuration_version", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.String(), nullable=False),
        sa.Column("candidates", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pool_batches")
    op.drop_table("pool_configuration_versions")
    op.drop_table("pools")
    for name in ("batch_id", "requested_date", "configuration_snapshot"):
        op.drop_column("tasks", name)
