"""
保存具体委托核对、范围恢复及旧备份补核审计。
"""

import sqlalchemy as sa
from alembic import op

revision = "0008_recovery"
down_revision = "0007_selling"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reconciliation_records",
        sa.Column("request_id", sa.String(), primary_key=True),
        sa.Column("order_id", sa.String(), nullable=True),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in ("scope", "evidence", "status", "message", "created_at")
        ],
    )
    op.create_table(
        "recovery_records",
        sa.Column("recovery_id", sa.String(), primary_key=True),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in (
                "backup_path",
                "backup_hash",
                "backup_created_at",
                "preserved_backup",
                "differences",
                "status",
                "created_at",
            )
        ],
    )


def downgrade() -> None:
    op.drop_table("recovery_records")
    op.drop_table("reconciliation_records")
