"""
P05 资产归属与账本合同。账户快照是外部证据而非单元余额；跨职责方法加入调用方事务。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import TYPE_CHECKING, Literal, Protocol

from .common import PositionKey, Security
from .formulas import PositionContext

if TYPE_CHECKING:
    from .execution import Fill, Plan


@dataclass(frozen=True)
class UnitConfig:
    """
    名额按不同证券计，分配仅针对本批新目标。
    """

    name: str
    max_holdings: int
    allocation: Literal["equal_batch", "remaining_slots"]


@dataclass(frozen=True)
class Unit:
    """
    交易单元配置及当前可核对的资源，现金和预占分别表达（元）。
    """

    unit_id: str
    config: UnitConfig
    archived: bool
    cash: Decimal
    reserved_cash: Decimal
    occupied_slots: int
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class Position:
    """
    一个单元一只证券的汇总份额；可卖量已扣数量预占。
    """

    position: PositionKey
    shares: int
    sellable_shares: int
    reserved_shares: int
    cost_price: Decimal


@dataclass(frozen=True)
class Lot:
    """
    余下批次与含费成本依据，归属导入批次不伪造本地成交。
    """

    lot_id: str
    position: PositionKey
    trading_date: date
    remaining_shares: int
    remaining_amount: Decimal
    remaining_fee: Decimal
    fill_id: str | None


@dataclass(frozen=True)
class FeeRule:
    """
    费率均为成交额比例（0.001=千一），最低佣金为元；同原单累计计算、分位四舍五入。
    """

    commission_rate: Decimal
    minimum_commission: Decimal
    buy_tax_rate: Decimal
    sell_tax_rate: Decimal


@dataclass(frozen=True)
class AccountHolding:
    """
    外部账户持有及当前可卖量；不推断单元归属。
    """

    security: Security
    shares: int
    sellable_shares: int


@dataclass(frozen=True)
class AccountFreeze:
    """
    终端证据已与本地原单身份明确匹配的冻结金额（元）或数量（股），不能从汇总冻结推断。
    """

    order_id: str
    cash: Decimal
    shares: int


@dataclass(frozen=True)
class AccountSnapshot:
    """
    已采集的账户可用资金和持仓；与本地原单预占交叉核对，不重复扣冻结。
    """

    account_snapshot_id: str
    received_at: datetime
    available_cash: Decimal
    holdings: tuple[AccountHolding, ...]
    frozen_cash: Decimal
    order_freezes: tuple[AccountFreeze, ...] = ()


@dataclass(frozen=True)
class Reservation:
    """
    原单剩余占用，买入以元、卖出以股表示；申请撤单不释放。
    """

    reservation_id: str
    order_id: str
    position: PositionKey
    cash: Decimal
    shares: int
    status: Literal["active", "released", "consumed"]


class Ledger(Protocol):
    """
    P04 读取持仓，P06 规划时读取最新资源、发送前重验并预占、确认成交后原子记账。
    只使用传入的事务和已采集的事实，不等待终端，不自行提交。
    """

    def units(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]: ...
    def positions(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Position, ...]: ...
    def reservations(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]: ...
    def available_cash(self, tx: Connection, account: AccountSnapshot) -> Decimal: ...
    def available_shares(self, tx: Connection, account: AccountSnapshot, security: Security) -> int: ...
    def context(
        self, tx: Connection, position: PositionKey, as_of: date, last: Decimal | None, *, need_held_days: bool = True
    ) -> PositionContext: ...
    def fee_rule(self, tx: Connection) -> FeeRule: ...
    def cumulative_fee(self, rule: FeeRule, side: Literal["buy", "sell"], amount: Decimal) -> Decimal: ...
    def reserve(self, tx: Connection, order_id: str, plan: Plan, account: AccountSnapshot) -> Reservation: ...
    def apply_fill(self, tx: Connection, plan: Plan, fill: Fill, previous_amount: Decimal) -> None: ...
    def release_remainder(self, tx: Connection, order_id: str) -> None: ...
