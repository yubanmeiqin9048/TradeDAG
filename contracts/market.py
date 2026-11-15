"""
最小闭环所需的只读行情及逐项证据合同，后续行情能力按需扩展。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from contracts.common import Security


@dataclass(frozen=True)
class InputEvidence:
    """
    单项真实出处、适用日期、原始获取时刻和版本；缓存重读不得刷新。
    """

    source_id: str
    trading_date: date
    source_time: datetime
    fetched_at: datetime
    fetched_monotonic: float
    version: str
    valid: bool
    reason: str = ""


@dataclass(frozen=True)
class MarketSnapshot:
    """
    最小买入输入；价格以元、开盘涨幅以百分数计，缺值不等于零。
    """

    security: Security
    trading_date: date
    ask_price: Decimal | None
    opening_rise: Decimal | None
    evidence: tuple[InputEvidence, ...]
    valid: bool
    reason: str = ""


class Market(Protocol):
    """
    提供确认的当前交易日与标准输入，不把本地工作日规则当日历。
    """

    def is_trading_date(self, trading_date: date) -> bool:
        """
        仅对已确认的日期返回真，覆盖缺失时不得猜测。
        """
        ...

    def snapshot(self, security: Security, trading_date: date) -> MarketSnapshot:
        """
        返回指定证券日期的行情及有效性证据。
        """
        ...
