"""
按证券及日期判断市场输入充分性与允许价格范围。
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

from contracts.common import Security
from contracts.market import MarketSnapshot


@dataclass(frozen=True)
class MarketDecision:
    """
    交易阶段、输入与规则充分性独立于行情请求成功；边界含等号，金额为元。
    """

    security: Security
    trading_date: date
    allowed: bool
    minimum_price: Decimal
    maximum_price: Decimal
    reason: str = ""


class MarketRules(Protocol):
    """
    独立评估指定证券日期的交易准入，缺少依据时阻止发送。
    """

    def evaluate(self, market: MarketSnapshot) -> MarketDecision:
        """
        返回适用规则与价格范围，不自行取得行情或发送委托。
        """
        ...
