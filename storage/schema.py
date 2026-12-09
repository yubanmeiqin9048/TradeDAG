"""
显式存储结构登记的数据模型；由各存储域声明表、索引、初始化动作及触发器规则。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from sqlite3 import Connection

from .change_tracking import ChangeRule


@dataclass(frozen=True)
class SchemaComponent:
    """
    单个存储域的显式结构登记项；初始化与格式校验共用同一登记声明。
    """

    name: str
    tables: tuple[str, ...]
    indexes: tuple[str, ...]
    install: Callable[[Connection], None]
    resource_triggers: tuple[str, ...] = ()
    change_rules: tuple[ChangeRule, ...] = ()
