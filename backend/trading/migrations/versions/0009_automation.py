"""
自动授权代次、独立跟踪配置和来源市场终端验收证据。
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_automation"
down_revision = "0008_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name, default in (
        ("buy_generation", "0"),
        ("sell_generation", "0"),
        ("sell_interval_seconds", "5"),
    ):
        op.add_column(
            "business_settings",
            sa.Column(name, sa.Integer(), nullable=False, server_default=default),
        )
    op.add_column(
        "business_settings",
        sa.Column(
            "order_tracking", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
    )
    op.add_column(
        "tasks", sa.Column("automation_generation", sa.Integer(), nullable=True)
    )
    op.create_table(
        "acceptance_evidence",
        sa.Column("evidence_id", sa.String(), primary_key=True),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in (
                "scope",
                "key",
                "item",
                "result",
                "verification",
                "verified_at",
                "version",
                "reference",
                "notes",
            )
        ],
    )


def downgrade() -> None:
    op.drop_table("acceptance_evidence")
    op.drop_column("tasks", "automation_generation")
    for name in (
        "order_tracking",
        "sell_interval_seconds",
        "sell_generation",
        "buy_generation",
    ):
        op.drop_column("business_settings", name)
