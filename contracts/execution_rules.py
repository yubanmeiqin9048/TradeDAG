"""
买入计算合同；核心不实现预算分配、定价或数量算法。
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from contracts.common import RunContext, Security
from contracts.configuration import ConfigurationSnapshot
from contracts.factors import ScreeningResult
from contracts.market import MarketSnapshot
from contracts.market_rules import MarketDecision
from contracts.terminal import AccountSnapshot


@dataclass(frozen=True)
class BuyPlan:
    """
    一份经过买入规则计算的计划；数量为整数股数，限价为元。
    """

    plan_id: str
    context: RunContext
    security: Security
    quantity: int
    limit_price: Decimal


class BuyingRules(Protocol):
    """
    最小闭环计算一份计划或明确无可买候选，后续扩展整批预算算法。
    """

    def plan(
        self,
        context: RunContext,
        snapshot: ConfigurationSnapshot,
        screening: ScreeningResult,
        market: MarketSnapshot,
        rules: MarketDecision,
        account: AccountSnapshot,
    ) -> BuyPlan | None:
        """
        消费同轮证据计算价格和数量，不自行发送或提交存储。
        """
        ...
