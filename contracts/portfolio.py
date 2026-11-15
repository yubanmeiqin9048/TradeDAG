"""
股池份额与预占账本合同；核算参与核心指定的事务，不自行提交。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot
from contracts.execution_rules import BuyingCapacity, BuyPlan
from contracts.terminal import AccountSnapshot, FillEvidence


@dataclass(frozen=True)
class Reservation:
    """
    关联执行身份的未成交资金预占；金额为元、余量为股。
    """

    order_id: str
    plan_id: str
    pool_id: str
    security: Security
    amount: Decimal
    remaining_quantity: int
    principal: Decimal = Decimal(0)
    fee: Decimal = Decimal(0)


@dataclass(frozen=True)
class Holding:
    """
    某股池已成交份额及含实际费用的成本，数量为股、成本为元。
    """

    pool_id: str
    security: Security
    quantity: int
    cost: Decimal
    principal: Decimal = Decimal(0)


@dataclass(frozen=True)
class HoldingLot:
    """
    实际成交日的不可变份额事实；本金不含费，cost 含费，供 T+1 与卖出核算。
    """

    lot_id: str
    order_id: str
    pool_id: str
    security: Security
    fill_id: str
    filled_on: date
    quantity: int
    principal: Decimal
    cost: Decimal


@dataclass(frozen=True)
class TradingPause:
    """
    持久暂停；security 为空表示全账户，pool_id 为空表示跨股池约束。
    """

    security: Security | None
    pool_id: str | None
    reason: str
    created_at: datetime


@dataclass(frozen=True)
class Ledger:
    """
    同一事务保存的现金、股池份额、预占和已核算逐笔证据。
    """

    cash: Decimal
    holdings: tuple[Holding, ...] = ()
    reservations: tuple[Reservation, ...] = ()
    fills: tuple[FillEvidence, ...] = ()
    lots: tuple[HoldingLot, ...] = ()
    pauses: tuple[TradingPause, ...] = ()


class Portfolio(Protocol):
    """
    只计算新的不可变账本；核心经同一事务保存计划、预占及进度。
    """

    def reserve(self, ledger: Ledger, snapshot: ConfigurationSnapshot, plan: BuyPlan, order_id: str) -> Ledger:
        """
        按预算与已有占用计算预占，不足时拒绝，不自行中途提交。
        """
        ...

    def account_fill(self, ledger: Ledger, plan: BuyPlan, order_id: str, fill: FillEvidence) -> Ledger:
        """
        对核心已校验且未入账的逐笔成交核算实际金额、费用、份额与剩余预占。
        """
        ...

    def buying_capacity(
        self, ledger: Ledger, snapshot: ConfigurationSnapshot, account: AccountSnapshot
    ) -> BuyingCapacity:
        """
        只计算持续预算及全账户预占后的可用量，不借其他股池预算。
        """
        ...
