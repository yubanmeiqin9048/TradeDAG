"""
工作台主业务库全部显式存储域登记集合，供生产存储集群与离线内存工作单元统一装配。
"""

from __future__ import annotations

from tradedag.formula import FORMULAS_SCHEMA
from tradedag.market import MARKET_SCHEMA
from tradedag.platform.db import CORE_SCHEMA, SchemaComponent
from tradedag.sources import SOURCES_SCHEMA
from tradedag.trading import TRADING_SCHEMAS
from tradedag.watchlist import WATCHLISTS_SCHEMA
from tradedag.workflow import WORKFLOWS_SCHEMA

ALL_SCHEMA_COMPONENTS: tuple[SchemaComponent, ...] = (
    CORE_SCHEMA,
    FORMULAS_SCHEMA,
    MARKET_SCHEMA,
    SOURCES_SCHEMA,
    WATCHLISTS_SCHEMA,
    WORKFLOWS_SCHEMA,
    *TRADING_SCHEMAS,
)

__all__ = [
    "ALL_SCHEMA_COMPONENTS",
]
