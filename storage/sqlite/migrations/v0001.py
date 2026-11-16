"""
仅供空目录初始化的新基线，不接入旧迁移链，不升级未知格式。
"""

from sqlalchemy.engine import Connection

from storage.sqlite.models import Base


def initialize(connection: Connection) -> None:
    """
    在调用方的新库事务中按当前 ORM 定义建立 DB11 基线；v0001 标识初始化脚本，不是库版本。
    """
    Base.metadata.create_all(connection)
