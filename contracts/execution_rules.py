"""
买入计算合同；核心不实现预算分配、定价或数量算法。
"""

from dataclasses import dataclass
from datetime import datetime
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


@dataclass(frozen=True)
class LotAllocation:
    """
    一笔剩余买入 lot 的卖出分配；quantity 为本单尚未消费的整数股。
    """

    lot_id: str
    quantity: int


@dataclass(frozen=True)
class HoldingAge:
    """
    日历确认的持有交易日数；未知为 None，到期锁存不因行情失败清除。
    """

    lot_id: str
    days: int | None
    duration_due: bool = False
    timed_due: bool = False


@dataclass(frozen=True)
class SellingCapacity:
    """
    本池全部剩余份额及不含费本金用于均价；allocations 仅含 T+1 且未预占份额。
    """

    quantity: int
    principal: Decimal
    allocations: tuple[LotAllocation, ...]


@dataclass(frozen=True)
class SellPlan:
    """
    固定价格与有序 lot 分配的卖出计划；不借外部或其他股池份额。
    """

    plan_id: str
    context: RunContext
    security: Security
    quantity: int
    limit_price: Decimal
    allocations: tuple[LotAllocation, ...]
    triggers: tuple[str, ...]
    resume_order_id: str | None = None


@dataclass(frozen=True)
class SellItem:
    """
    每证券的卖出条件、固定计划或阻断解释。
    """

    security: Security
    reason: str
    plan: SellPlan | None = None


class SellingRules(Protocol):
    """
    只计算到期锁存、条件与阶段价格，不查询账户、发送或提交。
    """

    def due(
        self, snapshot: ConfigurationSnapshot, ages: tuple[HoldingAge, ...], at: datetime
    ) -> tuple[HoldingAge, ...]:
        """
        使用确认的交易日数更新到期事实，保留已有锁存。
        """
        ...

    def plan(
        self,
        context: RunContext,
        snapshot: ConfigurationSnapshot,
        security: Security,
        capacity: SellingCapacity,
        ages: tuple[HoldingAge, ...],
        quote: QuoteResult,
        rules: MarketDecision,
    ) -> SellItem:
        """
        取全部剩余本金均价判条件，按阶段显式定价，数量不取整或拆单。
        """
        ...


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
