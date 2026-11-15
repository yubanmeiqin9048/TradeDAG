"""
买入计算合同；核心不实现预算分配、定价或数量算法。
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from contracts.common import RunContext, Security
from contracts.configuration import ConfigurationSnapshot
from contracts.factors import ScreeningResult
from contracts.market import OpeningResult, QuoteResult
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
    allocation: Decimal = Decimal(0)
    principal: Decimal = Decimal(0)
    fee: Decimal = Decimal(0)


@dataclass(frozen=True)
class BuyingCapacity:
    """
    当前未预占现金、股池剩余本金、已占槽位及全账户防重证券。
    """

    cash: Decimal
    remaining_principal: Decimal
    occupied: tuple[Security, ...]
    blocked: tuple[Security, ...]


@dataclass(frozen=True)
class BuyingInput:
    """
    一只候选的同轮规则和报价；失败原因保留在完整批次中。
    """

    security: Security
    quote: QuoteResult | None = None
    rules: MarketDecision | None = None
    opening: OpeningResult | None = None
    reason: str = ""


@dataclass(frozen=True)
class BuyItem:
    """
    保留来源顺序的逐股计划或跳过解释，开盘指标保留完整版本。
    """

    security: Security
    reason: str
    plan: BuyPlan | None = None
    opening: OpeningResult | None = None


class BuyingRules(Protocol):
    """
    完整批次排序和固定分配；非法数量、现金不足均跳过，不重新分配。
    """

    def plan_batch(
        self,
        context: RunContext,
        snapshot: ConfigurationSnapshot,
        screening: ScreeningResult,
        inputs: tuple[BuyingInput, ...],
        capacity: BuyingCapacity,
        account: AccountSnapshot,
    ) -> tuple[BuyItem, ...]:
        """
        消费同轮证据计算价格和数量，不自行发送或提交存储。
        """
        ...
