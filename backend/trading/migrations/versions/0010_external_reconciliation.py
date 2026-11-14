"""
保留首次账户证据边界及已核实的外部成交身份，不推定旧基线。
"""

import sqlalchemy as sa
from alembic import op

revision = "0010_external_reconciliation"
down_revision = "0009_automation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_evidence_boundary",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("history_start", sa.String(), nullable=False),
        sa.Column("captured_at", sa.String(), nullable=False),
        sa.Column("trusted", sa.Boolean(), nullable=False),
        sa.Column("reflected_fills", sa.String(), nullable=False),
        sa.Column("unresolved_stocks", sa.String(), nullable=False),
    )
    op.create_table(
        "external_account_fills",
        *[
            sa.Column(name, sa.String(), primary_key=True)
            for name in ("trading_date", "contract_no", "trade_id")
        ],
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in (
                "stock_code",
                "original_order_date",
                "side",
                "amount_yuan",
                "fee_yuan",
            )
        ],
        sa.Column("quantity", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("external_account_fills")
    op.drop_table("account_evidence_boundary")
