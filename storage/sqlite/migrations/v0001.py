"""
仅供空目录初始化的新基线，不接入旧迁移链，不升级未知格式。
"""

from sqlalchemy.engine import Connection

from storage.sqlite.models import Base


def initialize(connection: Connection) -> None:
    """
    在调用方的新库事务中建立版本一表结构。
    """
    Base.metadata.create_all(connection)
