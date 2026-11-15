"""
股池份额与预占账本合同；核算参与核心指定的事务，不自行提交。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot
from contracts.execution_rules import BuyingCapacity, BuyPlan, HoldingAge, LotAllocation, SellingCapacity, SellPlan
from contracts.terminal import AccountSnapshot, FillEvidence

if TYPE_CHECKING:
    from contracts.management import BudgetView, PositionView
    from contracts.market import CalendarResult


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
class SellReservation:
    """
    与原卖单及计划身份绑定的份额预占，分配按实际成交日与 lot_id 固定。
    """

    order_id: str
    plan_id: str
    pool_id: str
    security: Security
    remaining_quantity: int
    allocations: tuple[LotAllocation, ...]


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
    duration_due: bool = False
    timed_due: bool = False


@dataclass(frozen=True)
class TradingPause:
    """
    持久暂停；security 为空表示全账户，pool_id 为空表示跨股池约束。

    sell_only 仅限制本池卖出；order_id 绑定可能发送约束，可靠终态仅解除原单自身约束。
    """

    security: Security | None
    pool_id: str | None
    reason: str
    created_at: datetime
    sell_only: bool = False
    order_id: str | None = None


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
    sell_reservations: tuple[SellReservation, ...] = ()


class Portfolio(Protocol):
    """
    只计算新的不可变账本；核心经同一事务保存计划、预占及进度。
    """

    def public_budgets(
        self, ledger: Ledger, snapshots: tuple[ConfigurationSnapshot, ...], account: AccountSnapshot | None
    ) -> tuple["BudgetView", ...]:
        """
        只读投影本金、费用、槽位和已知账户量，不创建预占。
        """
        ...

    def public_positions(
        self, ledger: Ledger, account: AccountSnapshot | None, calendars: tuple["CalendarResult", ...], today: date
    ) -> tuple["PositionView", ...]:
        """
        按原 lot 与已保存完整日历投影 T+1，不把缺日历视为零日。
        """
        ...

    def reserve(self, ledger: Ledger, snapshot: ConfigurationSnapshot, plan: BuyPlan, order_id: str) -> Ledger:
        """
        按预算与已有占用计算预占，不足时拒绝，不自行中途提交。
        """
        ...

    def account_fill(self, ledger: Ledger, plan: BuyPlan | SellPlan, order_id: str, fill: FillEvidence) -> Ledger:
        """
        对核心已校验且未入账的逐笔成交核算实际金额、费用、份额与剩余预占。
        """
        ...

    def selling_capacity(
        self,
        ledger: Ledger,
        pool_id: str,
        security: Security,
        ages: tuple[HoldingAge, ...],
        account: AccountSnapshot,
    ) -> SellingCapacity:
        """
        账户可卖扣除所有池预占后，只按目标池的 T+1 lot 分配。
        """
        ...

    def reserve_sell(self, ledger: Ledger, plan: SellPlan, order_id: str) -> Ledger:
        """
        整单预占固定 lot 分配，不改变资金或预算本金。
        """
        ...

    def buying_capacity(
        self, ledger: Ledger, snapshot: ConfigurationSnapshot, account: AccountSnapshot
    ) -> BuyingCapacity:
        """
        只计算持续预算及全账户预占后的可用量，不借其他股池预算。
        """
        ...
