"""
保存逐笔持仓、卖出份额预占、账户基线及检查解释。
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_selling"
down_revision = "0006_orders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "position_lots",
        sa.Column("lot_id", sa.String(), primary_key=True),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in ("pool_id", "stock_code", "filled_on", "principal_yuan")
        ],
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("duration_due", sa.Boolean(), nullable=False),
        sa.Column("timed_due", sa.Boolean(), nullable=False),
    )
    # 已有可靠买入成交按各自成交日迁入；无法对应的旧归属不猜测可卖日。
    op.execute("""
        INSERT INTO position_lots
        SELECT trading_date || '|' || contract_no || '|' || trade_id,
               pool_id, stock_code, trading_date, amount_yuan, quantity, 0, 0
        FROM trade_fills WHERE side = 'buy'
    """)
    op.create_table(
        "sell_reservations",
        sa.Column("reservation_id", sa.String(), primary_key=True),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in (
                "operation_id",
                "pool_id",
                "stock_code",
                "status",
                "allocations",
                "triggers",
                "created_at",
            )
        ],
        sa.Column("quantity", sa.Integer(), nullable=False),
    )
    op.create_table(
        "account_holdings",
        sa.Column("stock_code", sa.String(), primary_key=True),
        *[
            sa.Column(name, sa.Integer(), nullable=False)
            for name in (
                "quantity",
                "sellable_quantity",
                "expected_quantity",
                "external_quantity",
            )
        ],
        sa.Column("fetched_at", sa.String(), nullable=False),
    )
    op.create_table(
        "sell_checks",
        sa.Column("operation_id", sa.String(), primary_key=True),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in ("pool_id", "items", "created_at")
        ],
    )


def downgrade() -> None:
    for table in (
        "sell_checks",
        "account_holdings",
        "sell_reservations",
        "position_lots",
    ):
        op.drop_table(table)
