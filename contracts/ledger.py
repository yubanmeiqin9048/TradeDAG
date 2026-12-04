"""
P05 资产归属与账本合同。账户快照是外部证据而非单元余额；跨职责方法加入调用方事务。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from sqlite3 import Connection
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, with_config

from .common import PositionKey, Security, Side
from .formulas import PositionContext

if TYPE_CHECKING:
    from .execution import Fill, Plan, PlanResources


CASH_UNAVAILABLE = "现金证据暂不可用"
CASH_DEFICIT = "账户资金少于已归属现金"


def submission_blockers(blockers: tuple[str, ...], side: Side) -> tuple[str, ...]:
    """
    旧账本差异原因原文保留兼容；现金差异仅限制买入，两处准入共享同一口径。
    """
    return tuple(reason for reason in blockers if side == "buy" or reason not in (CASH_UNAVAILABLE, CASH_DEFICIT))


@with_config(ConfigDict(extra="forbid"))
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


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FeeRule:
    """
    A 股交易费用按同一原单的累计成交金额计算，各项分别四舍五入到分。
    """

    commission_rate: Annotated[Decimal, Field(description="买卖双向的佣金费率，按成交金额的比例填写")]
    minimum_commission: Annotated[Decimal, Field(description="每笔委托的最低佣金，单位元")]
    transfer_fee_rate: Annotated[Decimal, Field(description="买卖双向的过户费率，按成交金额的比例填写")]
    stamp_tax_rate: Annotated[Decimal, Field(description="仅卖出收取的证券交易印花税率，按成交金额的比例填写")]


@dataclass(frozen=True)
class AccountHolding:
    """
    外部账户持有及当前可卖量；冻结卖出份额来自逐单证据，用于区分成熟与当日批次。
    """

    security: Security
    shares: int
    sellable_shares: int
    frozen_sell_shares: int = 0


@dataclass(frozen=True)
class ExternalAllocation:
    """
    人工成交固定分摊；空单元表示未分配，金额及规则计算费用为元，不是券商实收费用。
    """

    unit_id: str
    shares: int
    amount: Decimal
    calculated_fee: Decimal
    cash_delta: Decimal


@dataclass(frozen=True)
class ExternalTrade:
    """
    已核对入账的人工成交及固定归属；原始合同与成交编号保持前导零。
    """

    identity: str
    order_date: date
    contract_number: str
    fill_date: date
    fill_id: str
    security: Security
    side: Side
    occurred_at: datetime
    allocations: tuple[ExternalAllocation, ...]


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
    已采集的账户可用资金和持仓；现金未知时两个金额均为空，卖出可独立使用持仓。
    resource_revision 是采集前的本地资源版本；预占事务拒绝跨成交或释放的旧证据。
    """

    account_snapshot_id: str
    received_at: datetime
    available_cash: Decimal | None
    holdings: tuple[AccountHolding, ...]
    frozen_cash: Decimal | None
    resource_revision: Annotated[int, Field(description="采集前的本地资源版本；成交入账或预占释放后旧版本证据失效")]
    order_freezes: tuple[AccountFreeze, ...] = ()

    def is_fresh(self, now: datetime) -> bool:
        """
        按北京时间同日、采集至今零到五秒（含端点）判断能否复用。
        """
        beijing = timezone(timedelta(hours=8))
        return self.received_at.astimezone(beijing).date() == now.astimezone(beijing).date() and (
            0 <= (now - self.received_at).total_seconds() <= 5
        )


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
    def plan_resources(self, tx: Connection, plan: Plan) -> PlanResources:
        """
        在同一只读事务内按已采集的账户快照与当前账本展示计划资源。
        """
        ...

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
