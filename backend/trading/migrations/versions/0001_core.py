import sqlalchemy as sa
from alembic import op

revision = "0001_core"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "business_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("auto_buy", sa.Boolean(), nullable=False),
        sa.Column("auto_sell", sa.Boolean(), nullable=False),
    )
    op.execute(
        "INSERT INTO business_settings (id, version, auto_buy, auto_sell) "
        "VALUES (1, 1, 0, 0)"
    )

    op.create_table(
        "tasks",
        sa.Column("operation_id", sa.String(), primary_key=True),
        sa.Column("request_id", sa.String(), nullable=False, unique=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=True),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column("configuration_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
    )


def downgrade() -> None:
    raise RuntimeError("不支持数据库反向迁移，请使用经过校验的备份恢复。")
