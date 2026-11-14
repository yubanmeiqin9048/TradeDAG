"""
持久保存发送边界、委托证据、成交归属及暂停范围。
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_orders"
down_revision = "0005_buy_plans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trade_orders",
        sa.Column("order_id", sa.String(), primary_key=True),
        sa.Column("reservation_id", sa.String(), nullable=False, unique=True),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in (
                "operation_id",
                "pool_id",
                "stock_code",
                "batch_id",
                "trading_date",
                "configuration_snapshot",
                "side",
                "price_yuan",
                "status",
                "cancel_status",
                "filled_amount_yuan",
                "filled_fee_yuan",
                "message",
                "updated_at",
            )
        ],
        *[
            sa.Column(name, sa.Integer(), nullable=False)
            for name in ("configuration_version", "quantity", "filled_quantity")
        ],
        sa.Column("contract_no", sa.String()),
        sa.Column("possible_send_at", sa.String()),
    )
    op.create_table(
        "trade_fills",
        *[
            sa.Column(name, sa.String(), primary_key=True)
            for name in ("trading_date", "contract_no", "trade_id")
        ],
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in (
                "order_id",
                "pool_id",
                "stock_code",
                "side",
                "amount_yuan",
                "fee_yuan",
            )
        ],
        sa.Column("quantity", sa.Integer(), nullable=False),
    )
    op.create_table(
        "trading_pauses",
        sa.Column("scope", sa.String(), primary_key=True),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("trading_pauses")
    op.drop_table("trade_fills")
    op.drop_table("trade_orders")
