"""
保存买入计划、本金与费用预占，以及最小股池持仓归属账。
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_buy_plans"
down_revision = "0004_factors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "buy_plans",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("operation_id", sa.String(), nullable=False, unique=True),
        sa.Column("pool_id", sa.String(), nullable=False),
        sa.Column("batch_id", sa.String(), nullable=False),
        sa.Column("screening_operation_id", sa.String(), nullable=False),
        sa.Column("trading_date", sa.String(), nullable=False),
        sa.Column("configuration_version", sa.Integer(), nullable=False),
        sa.Column("configuration_snapshot", sa.String(), nullable=False),
        sa.Column("items", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
    )
    op.create_table(
        "buy_reservations",
        sa.Column("reservation_id", sa.String(), primary_key=True),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("pool_id", sa.String(), nullable=False),
        sa.Column("stock_code", sa.String(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("principal_yuan", sa.String(), nullable=False),
        sa.Column("fee_yuan", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
    )
    op.create_table(
        "pool_position_ledger",
        sa.Column("pool_id", sa.String(), primary_key=True),
        sa.Column("stock_code", sa.String(), primary_key=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("principal_yuan", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pool_position_ledger")
    op.drop_table("buy_reservations")
    op.drop_table("buy_plans")
