"""
股池份额与预占账本合同；核算参与核心指定的事务，不自行提交。
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot
from contracts.execution_rules import BuyPlan
from contracts.terminal import FillEvidence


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


@dataclass(frozen=True)
class Holding:
    """
    某股池已成交份额及含实际费用的成本，数量为股、成本为元。
    """

    pool_id: str
    security: Security
    quantity: int
    cost: Decimal


@dataclass(frozen=True)
class Ledger:
    """
    同一事务保存的现金、股池份额、预占和已核算逐笔证据。
    """

    cash: Decimal
    holdings: tuple[Holding, ...] = ()
    reservations: tuple[Reservation, ...] = ()
    fills: tuple[FillEvidence, ...] = ()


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
