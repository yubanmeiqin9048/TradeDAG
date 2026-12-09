"""
显式存储结构登记的数据模型；由各存储域声明表、索引、初始化动作及触发器规则。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from sqlite3 import Connection
from typing import Literal

from .change_tracking import ChangeRule


@dataclass(frozen=True)
class ResourceTrigger:
    """
    业务存储声明的账户资源版本推进条件。
    """

    table: str
    event: Literal["INSERT", "UPDATE", "DELETE"]
    condition: str

    @property
    def name(self) -> str:
        """
        返回初始化与格式校验共用的触发器名称。
        """
        return f"{self.table}_account_revision"


@dataclass(frozen=True)
class SchemaComponent:
    """
    单个存储域的显式结构登记项；初始化与格式校验共用同一登记声明。
    """

    name: str
    tables: tuple[str, ...]
    indexes: tuple[str, ...]
    install: Callable[[Connection], None]
    resource_triggers: tuple[ResourceTrigger, ...] = ()
    change_rules: tuple[ChangeRule, ...] = ()
