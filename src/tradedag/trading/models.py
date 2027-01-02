from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal, Protocol, cast

from pydantic import ConfigDict, Field, model_validator, with_config
from tradedag_sdk import BEIJING, Problem, Rejected, Security
from tradedag_sdk.terminal import ExternalOrderRef
from tradedag_sdk.types import PositionKey, Side

from tradedag.formula.models import (
    ConstantValue,
    FieldRefValue,
    PositionContext,
    ValueSpec,
)
from tradedag.kernel.rules import PricingOffsetMode, ShortagePolicy, lot_is_sellable
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.kernel.types import Form, TerminalCheckView, TerminalSessionStatus

_ZERO = Decimal(0)

type DifferenceCode = Literal["cash_unavailable", "cash_deficit", "holding_shortfall"]
type TradingEnvironment = Literal["live", "simulated"]
type PlanStatus = Literal["preview", "pending", "authorized", "invalid", "submitted"]
type OrderReconciliation = Literal["tracking", "needs_evidence", "reconciled"]
type SendState = Literal["not_sent", "possibly_sent", "terminal_received"]
type OrderTermination = Literal["unknown", "open", "filled", "remainder_cancelled", "rejected", "not_sent"]
type CancelState = Literal["none", "requested", "unknown", "confirmed", "rejected"]
type ResourceRejectionState = Literal["pending", "checking", "checked"]
type SimBookSide = Literal["ask", "bid", "auction"]
type OverviewRange = Literal["7d", "30d", "90d", "all"]
type OverviewAttributionDimension = Literal["unit", "workflow", "node", "security", "board"]

type PricingMode = Literal["counterparty", "same_side", "value"]
type PricingSourceKind = Literal["realtime", "frozen"]
type TradeAction = Literal["buy", "sell", "rebalance"]
type TradeUnitScope = Literal["inherit", "fixed"]
type BuySizingMode = Literal[
    "fixed_shares",
    "fixed_amount",
    "total_assets_pct",
    "equal_budget",
]
type SellSizingMode = Literal[
    "all",
    "fixed_shares",
    "fixed_amount",
    "position_pct",
    "sellable_pct",
]
type RebalanceSizingMode = Literal[
    "target_shares",
    "target_value",
    "target_weight_pct",
    "equal_weight_batch",
]
type TradeSizingMode = BuySizingMode | SellSizingMode | RebalanceSizingMode
type RebalanceDirection = Literal["both", "buy_only", "sell_only"]
type MinDeltaUnit = Literal["shares", "amount", "weight_pct"]

type OrderEventKind = Literal[
    "each_fill",
    "first_fill",
    "all_filled",
    "cancelled_remainder",
    "rejected_or_unsent",
    "any_terminal",
]
type OrderScope = Literal["current_workflow", "units"]

type BacktestMatchingMode = Literal["standard", "fine"]
type BacktestFineFallback = Literal["downgrade", "strict"]
type BacktestSlippageMode = Literal["ticks", "bps"]

CASH_DIFFERENCES: frozenset[DifferenceCode] = frozenset(("cash_unavailable", "cash_deficit"))

BUY_SIZING_MODES: tuple[BuySizingMode, ...] = (
    "fixed_shares",
    "fixed_amount",
    "total_assets_pct",
    "equal_budget",
)
SELL_SIZING_MODES: tuple[SellSizingMode, ...] = (
    "all",
    "fixed_shares",
    "fixed_amount",
    "position_pct",
    "sellable_pct",
)
REBALANCE_SIZING_MODES: tuple[RebalanceSizingMode, ...] = (
    "target_shares",
    "target_value",
    "target_weight_pct",
    "equal_weight_batch",
)
BOOK_PRICING_MODES: frozenset[PricingMode] = frozenset({"counterparty", "same_side"})
_DIRECT_PLAN_TIME_MARKET_FIELDS: frozenset[str] = frozenset(
    ("last", "open", "previous_close", "upper_limit", "lower_limit")
)


class AccountRefreshNeeded(Rejected):
    """
    当前账户存在可重试的读取阻断，可在固定计划原期限内触发一次完整核对。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(Problem("read_failed", reason))


@dataclass(frozen=True)
class UnitBlocker:
    """
    账户核对得到的单元差异；准入按 code 判断，message 只供展示。
    """

    code: Annotated[DifferenceCode, Field(description="差异类型码：现金不可用、现金不足或持仓少于已归属份额")]
    security: Annotated[Security | None, Field(description="持仓差异涉及的证券；现金差异为空")]
    message: Annotated[str, Field(description="面向用户的中文差异说明")]


def difference_blocker(code: DifferenceCode, security: Security | None = None) -> UnitBlocker:
    """
    按差异类型码生成单元阻断及其展示文案。
    """
    if code == "cash_unavailable":
        message = "现金证据暂不可用"
    elif code == "cash_deficit":
        message = "账户资金少于已归属现金"
    else:
        message = "账户持仓少于已归属份额"
        if security:
            name = f"{security.name} " if security.name else ""
            message += f"：{name}{security.market}{security.code}"
    return UnitBlocker(code, security, message)


def submission_blockers(blockers: tuple[UnitBlocker, ...], side: Side, security: Security) -> tuple[UnitBlocker, ...]:
    """
    返回会阻止该方向及证券的新委托差异；现金差异仅限制买入。
    """
    return tuple(b for b in blockers if (side == "buy" and b.code in CASH_DIFFERENCES) or b.security == security)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FeeRule:
    """
    A 股普通股票与场内 ETF 的交易费用按同一原单的累计成交金额计算，各项分别四舍五入到分；
    场内 ETF 固定免征印花税与过户费，按独立的 ETF 佣金费率与 ETF 最低佣金计收。
    写入时由字段约束拒绝负数和非有限值，计算时不再重验。
    """

    commission_rate: Annotated[
        Decimal, Field(ge=0, description="普通股票买卖双向的佣金费率，按成交金额的比例填写，非负")
    ]
    minimum_commission: Annotated[Decimal, Field(ge=0, description="普通股票每笔委托的最低佣金，单位元，非负")]
    transfer_fee_rate: Annotated[
        Decimal, Field(ge=0, description="普通股票买卖双向的过户费率，按成交金额的比例填写，非负")
    ]
    stamp_tax_rate: Annotated[
        Decimal, Field(ge=0, description="普通股票仅卖出收取的证券交易印花税率，按成交金额的比例填写，非负")
    ]
    etf_commission_rate: Annotated[
        Decimal, Field(ge=0, description="场内 ETF 买卖双向的佣金费率，按成交金额的比例填写，非负")
    ]
    etf_minimum_commission: Annotated[Decimal, Field(ge=0, description="场内 ETF 每笔委托的最低佣金，单位元，非负")]


DEFAULT_SIMULATION_FEE = FeeRule(
    Decimal("0.00025"),
    Decimal(5),
    Decimal("0.00001"),
    Decimal("0.0005"),
    Decimal("0.00025"),
    Decimal(5),
)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UnitConfig:
    """
    持股名额按不同证券计；可选单股最大仓位上限（0 到 1 之间比例，如 0.30 表示 30%）与单元持久基准总仓位上限
    （0 到 1 之间比例，默认 1 表示 100% 满仓，0 表示仅允许卖出）仅约束主动增持。
    """

    name: str
    max_holdings: int
    max_single_position_pct: Annotated[
        Decimal | None,
        Field(description="可选单股最大仓位比例（0 < pct <= 1，例如 0.30 表示 30%）；为空表示不限"),
    ] = None
    base_position_limit_pct: Annotated[
        Decimal,
        Field(
            default=Decimal(1),
            ge=0,
            le=1,
            description="单元持久基准总仓位比例上限（0 <= pct <= 1，默认 1 表示 100% 满仓，0 表示仅允许卖出）",
        ),
    ] = Decimal(1)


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
    occupied_holding_quota: Annotated[int, Field(description="已占用的持股名额数：持仓证券与在途买单证券去重计数")]
    blockers: Annotated[tuple[UnitBlocker, ...], Field(description="待核对的账户差异；存在时受影响方向不得新委托")]
    environment: Annotated[TradingEnvironment, Field(description="创建时确定的交易环境，实盘或模拟")] = "live"
    fee_rule: Annotated[FeeRule | None, Field(description="虚拟单元独立费用规则，实盘统一使用账户规则")] = None
    cycle_id: Annotated[str | None, Field(description="当前模拟周期身份，实盘为空")] = None
    submission_paused: Annotated[bool, Field(description="重置后暂停本单元新委托，直至主动恢复")] = False
    daily_position_limit_pct: Annotated[
        Decimal | None,
        Field(description="单交易日临时总仓位比例上限（0 <= pct <= 1）；为空表示无临时覆盖"),
    ] = None
    daily_limit_date: Annotated[
        date | None,
        Field(description="单交易日临时总仓位上限对应的北京交易日；为空表示无临时覆盖"),
    ] = None

    def effective_position_limit_pct(self, on_date: date) -> Decimal:
        """
        返回单元在指定北京交易日生效的总仓位比例上限；仅当单交易日临时覆盖日期匹配时生效，否则使用持久基准上限。
        """
        if self.daily_position_limit_pct is not None and self.daily_limit_date == on_date:
            return self.daily_position_limit_pct
        return self.config.base_position_limit_pct


def resolve_manual_limit_trading_date(
    now: datetime,
    trading_day_fn: Callable[[date], Literal["open", "closed", "unknown"]],
) -> date:
    """
    解析手动设置单交易日总仓位上限的目标北京交易日。

    当日为开市交易日且北京时刻早于 15:00:00 时作用于当日；否则从次日起向后查找 30 个自然日内首个开市交易日，
    仍无法确定时抛出 blocked 拒绝。
    """
    local = now.astimezone(BEIJING)
    current_day = local.date()
    if trading_day_fn(current_day) == "open" and local.time() < time(15, 0, 0):
        return current_day
    for offset in range(1, 31):
        candidate = current_day + timedelta(days=offset)
        if trading_day_fn(candidate) == "open":
            return candidate
    raise Rejected(Problem("blocked", "无法从交易日历确定下一交易日"))


def compute_open_budget(
    available_cash: Decimal,
    total_assets: Decimal | None,
    effective_limit_pct: Decimal,
) -> Decimal | None:
    """
    计算交易单元在当前生效总仓位上限下的可开仓总资金预算（元）。

    上限为 0% 时直接返回 0（免行情）；上限为 100% 时直接返回当前可用现金（免行情）；
    上限位于 (0%, 100%) 区间时须保留至少 (1 - effective_limit_pct) * total_assets 的现金底线，缺少总资产估值时返回 None。
    """
    if effective_limit_pct <= _ZERO:
        return _ZERO
    cash = max(_ZERO, available_cash)
    if effective_limit_pct >= Decimal(1):
        return cash
    if total_assets is None:
        return None
    floor_cash = (Decimal(1) - effective_limit_pct) * total_assets
    return min(cash, max(_ZERO, cash - floor_cash))


@dataclass(frozen=True)
class CashAdjustment:
    """
    模拟资金流水，金额均为元。
    """

    adjusted_at: Annotated[datetime, Field(description="资金调整时间")]
    amount: Annotated[Decimal, Field(description="正数追加、负数减少的金额（元）")]
    balance: Annotated[Decimal, Field(description="调整后的现金余额（元）")]


@dataclass(frozen=True)
class SimulationTrade:
    """
    一笔已入账模拟成交，金额与费用均为元。
    """

    order_id: Annotated[str, Field(description="原单身份")]
    fill_id: Annotated[str, Field(description="成交身份")]
    trading_date: Annotated[date, Field(description="成交交易日")]
    security: Annotated[Security, Field(description="成交证券")]
    side: Annotated[Side, Field(description="买卖方向")]
    shares: Annotated[int, Field(description="成交股数")]
    amount: Annotated[Decimal, Field(description="成交金额（元）")]
    fee: Annotated[Decimal, Field(description="本次成交费用增量（元）")]


@dataclass(frozen=True)
class SimulationCycle:
    """
    单元一次独立模拟的现金与盈亏，净追加资金排除在交易盈亏外。
    """

    cycle_id: Annotated[str, Field(description="模拟周期身份")]
    started_at: Annotated[datetime, Field(description="创建或重置单元的时间")]
    ended_at: Annotated[datetime | None, Field(description="周期结束时间，当前周期为空")]
    initial_cash: Annotated[Decimal, Field(description="初始资金（元）")]
    cash: Annotated[Decimal, Field(description="当前或期末现金（元）")]
    net_adjustment: Annotated[Decimal, Field(description="本期净追加金额（元）")]
    realized_pnl: Annotated[Decimal, Field(description="卖出净收入扣除已售含费成本的已实现盈亏（元）")]
    adjustments: Annotated[tuple[CashAdjustment, ...], Field(description="按入账顺序列出的资金调整流水")]
    trades: Annotated[tuple[SimulationTrade, ...], Field(description="按入账顺序列出的模拟成交")]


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
    same_day_sellable: Annotated[
        bool, Field(description="该批次是否允许在买入当日卖出（仅确认支持 T+0 的场内 ETF 为真）")
    ] = False

    def is_sellable_on(self, as_of: date, *, allow_same_day_etf: bool = False) -> bool:
        """
        判断该批次在目标判定日是否可卖：早于判定日的历史批次可卖；买入当日仅确认支持当日回转或允许场内 ETF 当日核对时可卖。
        """
        return lot_is_sellable(
            self.position.security, self.trading_date, as_of, self.same_day_sellable or allow_same_day_etf
        )


@dataclass(frozen=True)
class LotConsumption:
    """
    FIFO 卖出后单条单元批次的剩余股数与剩余含费成本更新项。
    """

    lot_id: str
    remaining_shares: int
    remaining_amount: Decimal
    remaining_fee: Decimal
    source_fill_id: str | None
    buy_date: date
    shares_removed: int
    cost_removed: Decimal


@dataclass(frozen=True)
class DividendSettlement:
    """
    盘前除权除息与送转股结算结果，供纯内存回测账本或外层流水登记复用。
    """

    unit_id: str
    security: Security
    ex_date: date
    base_shares: int
    cash_dividend_per_10: Decimal
    bonus_shares_per_10: Decimal
    cash_payout: Decimal
    added_shares: int
    rights_shares_per_10: Decimal = _ZERO
    rights_price: Decimal = _ZERO
    rights_subscribed_shares: int = 0
    rights_cost: Decimal = _ZERO


@dataclass(frozen=True)
class ActiveCycleBaseline:
    """
    虚拟交易单元当前活动模拟周期的本金基准（起始时刻、初始资金与净追加调整，元）。
    """

    unit_id: str
    cycle_id: str
    started_at: datetime
    initial_cash: Decimal
    net_adjustment: Decimal


@dataclass(frozen=True)
class LedgerPosting:
    """
    已入账成交的账本原始记账记录；按入账次序供总览交易分析重放 FIFO 成本与归因收益。
    """

    fill_id: str
    order_id: str
    plan_id: str
    unit_id: str
    cycle_id: str | None
    environment: TradingEnvironment
    security: Security
    side: Side
    trading_date: date
    shares: int
    amount: Decimal
    fee: Decimal
    cost_removed: Decimal
    batch_id: str = ""
    main_node_id: str = ""
    limit_price: Decimal = _ZERO
    confirmation: Literal["manual", "auto"] = "manual"
    commission_rate: Decimal = _ZERO
    minimum_commission: Decimal = _ZERO
    occurred_at: datetime | None = None
    broker_fill_id: str = ""
    same_day_sellable: bool = False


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
class ExternalFill:
    """
    经终端边界核验的外部逐笔成交事实；金额为元，数量为股，证券与买卖方向已归入宿主口径。
    """

    reference: ExternalOrderRef
    fill_date: date
    fill_id: str
    security: Security
    side: Side
    quantity: int
    amount: Decimal
    occurred_at: datetime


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
    resource_revision 是与本轮实测证据核对时纳入的本地资源版本。
    """

    account_snapshot_id: str
    received_at: datetime
    available_cash: Decimal | None
    holdings: tuple[AccountHolding, ...]
    frozen_cash: Decimal | None
    resource_revision: Annotated[int, Field(description="与本轮实测证据核对时纳入的本地资源版本")]
    order_freezes: tuple[AccountFreeze, ...] = ()


@dataclass(frozen=True)
class ReconciliationCheck:
    """
    一项核对的实际结果；因其他证据失败而未取得时明确标记为未核验。
    """

    state: Annotated[Literal["verified", "failed", "unverified"], Field(description="已核验、失败或未核验")]
    reason: Annotated[str | None, Field(description="未通过的脱敏原因")]


@dataclass(frozen=True)
class ReconciliationChecks:
    """
    各项证据的独立核对结果。
    """

    identity: Annotated[ReconciliationCheck, Field(description="当前终端资金账户与交易日的身份核对")]
    activity: Annotated[ReconciliationCheck, Field(description="委托、成交的连续区间覆盖及一致性核对")]
    cash: Annotated[ReconciliationCheck, Field(description="可用现金、冻结现金及现金总额的核对")]
    holdings: Annotated[ReconciliationCheck, Field(description="总持仓、可卖数量及账本份额的核对")]
    freezes: Annotated[ReconciliationCheck, Field(description="逐单资金和证券冻结的证据核对")]


@dataclass(frozen=True)
class CashSync:
    """
    以终端实测总现金同步未分配现金的核对记录；差额不直接认定为手续费、结息或其他单一原因。
    """

    previous_unassigned_cash: Annotated[Decimal, Field(description="同步前的账面未分配现金，单位元")]
    measured_total_cash: Annotated[Decimal, Field(description="终端实测总现金（可用加冻结），单位元")]
    unassigned_cash: Annotated[
        Decimal, Field(description="同步后的未分配现金（实测总现金减去已归属单元现金合计），单位元")
    ]
    delta: Annotated[Decimal, Field(description="现金同步差额（实测总现金减去同步前账本估算总现金），单位元")]
    account_snapshot_id: Annotated[str, Field(description="本次同步依据的账户快照身份")]
    synced_at: Annotated[datetime, Field(description="本次未分配现金同步的完成时间")]


@dataclass(frozen=True)
class AccountReconciliation:
    """
    保存的完整核对结果；有任一未通过项时保留上次连续覆盖，并提供本次可用的实测证据。
    """

    complete: Annotated[bool, Field(description="身份、活动、资金、持仓和冻结均已核验")]
    checked_at: Annotated[datetime, Field(description="本轮核对结束时间")]
    covered_through: Annotated[date | None, Field(description="最近成功覆盖的北京时间日期，含当天")]
    checks: ReconciliationChecks
    snapshot: Annotated[AccountSnapshot | None, Field(description="本轮取得的账户快照，未取得时为空")]
    cash_sync: Annotated[
        CashSync | None, Field(default=None, description="本轮核对以实测现金同步未分配余额的记录；未执行同步时为空")
    ] = None


@dataclass(frozen=True)
class AccountBaseline:
    """
    成功核对后确定的账户推算起点；活动范围为北京时间日期，含起止两端。
    """

    account_snapshot_id: Annotated[str, Field(description="作为核对依据的终端实测快照身份")]
    snapshot_received_at: Annotated[datetime, Field(description="基准快照的原始采集时间")]
    checked_at: Annotated[datetime, Field(description="建立本基准的核对结束时间")]
    activity_observed_at: Annotated[datetime, Field(description="建立本基准的账户活动观测时间")]
    covered_from: Annotated[date, Field(description="建立本基准的重叠补采起始日")]
    covered_through: Annotated[date, Field(description="建立本基准时连续活动覆盖的结束日")]
    resource_revision: Annotated[int, Field(description="基准已纳入的本地资源版本")]


@dataclass(frozen=True)
class AccountResourceIssue:
    """
    账户推算受影响的范围及待核对原因。
    """

    scope: Annotated[Literal["all", "cash", "holdings", "security"], Field(description="失效范围")]
    security: Annotated[Security | None, Field(description="仅局部证券异常时提供证券身份")]
    reason: Annotated[str, Field(description="证据缺失或差异原因")]


@dataclass(frozen=True)
class ProjectedAccountHolding:
    """
    账户层推算份额，受证据异常影响的数量为空。
    """

    security: Annotated[Security, Field(description="推算份额对应的证券身份")]
    shares: Annotated[int | None, Field(description="推算持有股数，证据不可用时为空")]
    sellable_shares: Annotated[int | None, Field(description="扣除冻结及预占的推算可卖股数，证据不可用时为空")]


@dataclass(frozen=True)
class AccountResources:
    """
    以账户核对基准和当前本地账本推算的账户层资源，费用按本地规则计算。
    """

    baseline: Annotated[AccountBaseline | None, Field(description="推算依据，尚未成功核对时为空")]
    available_cash: Annotated[Decimal | None, Field(description="扣除冻结及预占的推算可用现金，单位元，未知时为空")]
    holdings: Annotated[tuple[ProjectedAccountHolding, ...], Field(description="推算持仓及按证券区分的可卖股数")]
    issues: Annotated[tuple[AccountResourceIssue, ...], Field(description="阻断推算的证据影响范围及原因")]
    cash_sync: Annotated[
        CashSync | None, Field(default=None, description="最近一次未分配现金同步记录；尚未执行同步时为空")
    ] = None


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


@dataclass(frozen=True)
class Pricing:
    """
    委托限价规则。支持对手方、同侧盘口（1 至 5 档）与统一值规约（常量固定价、行情字段、内联表达式或公式输出）；
    支持按金额（元）或比例（如 0.02 表示 +2%）偏移，按目标证券最小报价单位四舍五入后再校验涨跌停边界，
    可选开启超涨跌停边界自动截断至涨停价或跌停价。
    """

    mode: Annotated[PricingMode, Field(description="定价方式：counterparty、same_side 或 value")] = "value"
    rank: Annotated[
        int | None,
        Field(description="盘口档位 1 至 5；仅 counterparty、same_side 可用，为空时默认 1 档"),
    ] = None
    value: Annotated[
        ValueSpec | None,
        Field(description="价格依据；仅 mode 为 value 时使用（常量、字段引用、内联表达式或公式输出）"),
    ] = None
    offset_mode: Annotated[
        PricingOffsetMode,
        Field(description="价格偏移方式：none（不偏移）、amount（按元偏移）、ratio（按比例偏移，0.02 表示 +2%）"),
    ] = "none"
    offset_value: Annotated[
        Decimal,
        Field(description="价格偏移量；none 时为 0，amount 单位元，ratio 为比例（须大于 -1）"),
    ] = _ZERO
    clamp_to_limits: Annotated[
        bool,
        Field(description="委托限价超出当日涨跌停边界时是否自动截断至涨停价或跌停价；关闭时超界拒绝规划"),
    ] = False


def is_direct_plan_time_price_spec(spec: ValueSpec) -> bool:
    """
    判断价格依据是否可直接由交易规划阶段结合实时行情求值，无需工作流节点预先求值。
    """
    return isinstance(spec, ConstantValue) or (
        isinstance(spec, FieldRefValue)
        and spec.namespace == "market"
        and spec.field in _DIRECT_PLAN_TIME_MARKET_FIELDS
        and spec.security is None
        and spec.fallback is None
    )


@dataclass(frozen=True)
class TradeSizing:
    """
    交易节点的数量与资金分配表达；支持固定值、可用字段、内联表达式与公式输出。
    百分比统一以比例口径存储（如 0.2 表示 20%），金额单位为元，股数单位为股。
    """

    mode: Annotated[
        TradeSizingMode,
        Field(
            description=(
                "数量方式：买入支持 fixed_shares/fixed_amount/total_assets_pct/equal_budget；"
                "卖出支持 all/fixed_shares/fixed_amount/position_pct/sellable_pct；"
                "调仓支持 target_shares/target_value/target_weight_pct/equal_weight_batch"
            )
        ),
    ]
    value: Annotated[
        ValueSpec | None,
        Field(description="数量、金额或比例值来源（固定值、字段、表达式或公式输出）；all 为空"),
    ] = None
    direction: Annotated[
        RebalanceDirection,
        Field(description="调仓方向：both（双向，默认）、buy_only（仅买入）、sell_only（仅卖出）"),
    ] = "both"
    min_delta: Annotated[
        ValueSpec | None,
        Field(description="调仓最小调整差额阈值；为空表示关闭，达到阈值（含等号）后按完整差额规划"),
    ] = None
    min_delta_unit: Annotated[
        MinDeltaUnit,
        Field(description="调仓最小调整差额单位：shares（股）、amount（元）、weight_pct（仓位比例，如 0.01 表示 1%）"),
    ] = "amount"
    scale_with_position_limit: Annotated[
        bool,
        Field(
            default=True,
            description="比例模式是否乘以单元当前生效总仓位上限等比缩放（适用于 total_assets_pct、target_weight_pct、equal_weight_batch）",
        ),
    ] = True
    reserve_for_remaining_quota: Annotated[
        bool,
        Field(
            default=False,
            description="仅 equal_budget 有效：是否按单元剩余持股名额留余（仅用于新开仓）",
        ),
    ] = False


@dataclass(frozen=True)
class TradeRule:
    """
    交易执行规则。priority 数字越小优先级越高，默认 0（同级对称裁决）。
    """

    priority: Annotated[int, Field(description="仲裁优先级，数字越小优先级越高，默认 0（同级）")] = 0
    pricing: Pricing = field(default_factory=lambda: Pricing("value", value=FieldRefValue("market", "previous_close")))
    confirmation: Literal["manual", "auto"] = "manual"
    shortage_policy: Annotated[
        ShortagePolicy,
        Field(description="资金或可卖量不足时的处理方式：best_effort（尽量执行）或 skip（整笔跳过）"),
    ] = "best_effort"


def default_trade_pricing(action: TradeAction) -> Pricing:
    """
    返回指定交易操作的默认定价规则；调仓默认对手一档，买入与卖出默认有效昨收。
    """
    if action == "rebalance":
        return Pricing("counterparty", rank=1)
    return Pricing("value", value=FieldRefValue("market", "previous_close"))


def default_trade_sizing(action: TradeAction, mode: TradeSizingMode | None = None) -> TradeSizing:
    """
    返回指定交易操作及数量方式的规范默认 TradeSizing 模板，供后端目录与前端编辑器共享单一事实来源。
    """
    resolved: TradeSizingMode
    if mode is None:
        resolved = "fixed_shares" if action == "buy" else "all" if action == "sell" else "target_weight_pct"
    else:
        resolved = mode
    if resolved == "all":
        return TradeSizing("all")
    if resolved == "fixed_shares":
        return TradeSizing("fixed_shares", value=ConstantValue(100.0, "shares"))
    if resolved == "fixed_amount":
        return TradeSizing("fixed_amount", value=ConstantValue(10000.0, "yuan"))
    if resolved == "total_assets_pct":
        return TradeSizing("total_assets_pct", value=ConstantValue(0.1, "percent"))
    if resolved == "equal_budget":
        return TradeSizing("equal_budget", value=ConstantValue(1.0, "percent"))
    if resolved == "position_pct":
        return TradeSizing("position_pct", value=ConstantValue(0.5, "percent"))
    if resolved == "sellable_pct":
        return TradeSizing("sellable_pct", value=ConstantValue(1.0, "percent"))
    if resolved == "target_shares":
        return TradeSizing("target_shares", value=ConstantValue(100.0, "shares"))
    if resolved == "target_value":
        return TradeSizing("target_value", value=ConstantValue(10000.0, "yuan"))
    if resolved == "equal_weight_batch":
        return TradeSizing("equal_weight_batch", value=ConstantValue(0.8, "percent"))
    return TradeSizing("target_weight_pct", value=ConstantValue(0.1, "percent"))


def default_pricing_for_mode(mode: PricingMode) -> Pricing:
    """
    返回指定定价方式的默认 Pricing 模板，供前后端共享。
    """
    if mode in BOOK_PRICING_MODES:
        return Pricing(mode, rank=1)
    return Pricing("value", value=FieldRefValue("market", "last"))


@dataclass(frozen=True)
class SubmissionPermissions:
    """
    单个工作流轮次在实盘与模拟两个交易环境上各自具备的提交授权状态。
    """

    live: bool
    simulated: bool

    def allows(self, environment: TradingEnvironment) -> bool:
        """
        判断指定交易环境在本轮是否允许提交。
        """
        return self.live if environment == "live" else self.simulated


class SubmissionGate(Protocol):
    """
    工作流域向交易执行域注入的提交闸门协议：在规划与发送前同一事务重验图、轮次、按环境授权与依据期限；拒绝抛 Rejected。
    """

    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions: ...

    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        *,
        environment: TradingEnvironment = "live",
    ) -> None: ...


@dataclass(frozen=True)
class Intent:
    """
    同轮成功路径的有序交易意图；保留原操作、数量表达、源节点、原结果与最早期限。
    """

    intent_id: str
    result_id: str
    node_id: str
    sequence: int
    position: PositionKey
    action: Annotated[TradeAction, Field(description="交易节点原始操作：buy（买入）、sell（卖出）、rebalance（调仓）")]
    sizing: Annotated[TradeSizing, Field(description="交易节点原始数量表达")]
    rule: TradeRule
    deadline: datetime
    environment: Annotated[TradingEnvironment, Field(description="意图所属交易环境：实盘或模拟")] = "live"
    deadline_reason: Annotated[str | None, Field(description="意图继承截止时间的来源说明")] = None
    resolved_base_price: Annotated[
        Decimal | None,
        Field(description="字段或公式定价在工作流节点求值得到的基础价格（元，偏移前）；盘口或行情基础定价为空"),
    ] = None
    pricing_input_ids: Annotated[
        tuple[str, ...],
        Field(description="字段或公式定价求值使用的行情与输入依据身份"),
    ] = ()
    pricing_realtime: Annotated[
        bool | None,
        Field(description="字段或公式定价是否依赖实时行情；False 表示已固定的上游字段或静态口径"),
    ] = None
    pricing_observed_at: Annotated[
        datetime | None,
        Field(description="字段或公式实时定价依据的采集时点；已固定上游字段为空"),
    ] = None
    pricing_error: Annotated[
        str | None,
        Field(description="字段或公式定价求值失败原因；为空表示无错误"),
    ] = None
    sizing_value: Annotated[
        Decimal | None,
        Field(description="节点阶段求值固定的数量、金额或比例实值；直接规划常量时可为空"),
    ] = None
    min_delta_value: Annotated[
        Decimal | None,
        Field(description="调仓最小调整差额阈值的求值实值"),
    ] = None
    batch_size: Annotated[
        int | None,
        Field(description="同节点同单元本批有效输入证券数，供本批等权等批级分配使用"),
    ] = None
    max_buy_count: Annotated[
        int | None,
        Field(description="买入节点配置的本次最多买入证券数上限；为空表示不限"),
    ] = None
    sizing_problem: Annotated[
        str | None,
        Field(description="节点阶段求值交易数量或阈值失败时的原因说明"),
    ] = None


@dataclass(frozen=True)
class Batch:
    """
    一图一轮的全部成功交易路径，在收拢完成后一次进入账户规划。
    plan_seconds 从计划生成时起算，不能延长意图传入的绝对截止时点。
    """

    batch_id: str
    workflow_id: str
    run_id: str
    intents: tuple[Intent, ...]
    plan_seconds: int = 60


@dataclass(frozen=True)
class PlanningDecision:
    """
    同轮规划对单条交易意图的裁决记录；被阻挡或冲突时固定裁决所见的计划、原单或来源意图身份。
    """

    intent_id: str
    reason: str
    blocking_plan_id: str | None = None
    blocking_order_id: str | None = None
    conflicting_intent_ids: tuple[str, ...] = ()
    conflicting_node_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanningSkip:
    """
    本批一项命中意图未生成计划的原因。阻挡或冲突来源身份固定到裁决时的计划、原单或同批意图。
    """

    intent_id: Annotated[str, Field(description="本交易批次内被跳过的意图身份")]
    reason: Annotated[str, Field(description="未生成计划的原因")]
    blocking_plan_id: Annotated[str | None, Field(description="阻挡本意图的未发送计划身份")]
    blocking_order_id: Annotated[str | None, Field(description="阻挡本意图的未决原单身份")]
    conflicting_intent_ids: Annotated[
        tuple[str, ...], Field(description="同批冲突或更高优先级裁决中涉及的来源意图身份列表")
    ] = ()
    conflicting_node_ids: Annotated[
        tuple[str, ...], Field(description="同批冲突或更高优先级裁决中涉及的来源交易节点身份列表")
    ] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunPreviewSkip:
    """
    试运行交易规划中被跳过意图的完整说明，不写入正式交易决策表。
    """

    intent_id: Annotated[str, Field(description="试运行批次内临时意图标识")]
    node_id: Annotated[str, Field(description="来源交易节点标识")]
    position: Annotated[PositionKey, Field(description="对应交易单元与证券")]
    action: Annotated[TradeAction, Field(description="交易节点原始操作")]
    reason: Annotated[str, Field(description="未生成预览计划的原因")]
    blocking_plan_id: Annotated[str | None, Field(description="阻挡该意图的正式未发计划标识")] = None
    blocking_order_id: Annotated[str | None, Field(description="阻挡该意图的正式在途原单标识")] = None
    conflicting_intent_ids: Annotated[tuple[str, ...], Field(description="同批冲突涉及的来源意图标识")] = ()
    conflicting_node_ids: Annotated[tuple[str, ...], Field(description="同批冲突涉及的来源交易节点标识")] = ()


@dataclass(frozen=True)
class PlanResources:
    """
    同一查询时点的计划金额与可用资源，账户数据标明证据时间。
    """

    plan_amount: Annotated[Decimal, Field(description="固定限价乘计划股数，单位元，未含费用")]
    unit_available_cash: Annotated[Decimal, Field(description="归属现金扣除本单元在途买单预占，单位元")]
    unit_sellable_shares: Annotated[int, Field(description="本单元该证券当前可卖股数")]
    remaining_holding_quota: Annotated[int, Field(description="本单元剩余可用持股名额")]
    account_baseline: Annotated[AccountBaseline | None, Field(description="本地推算使用的账户核对基准")]
    account_resource_issues: Annotated[
        tuple[AccountResourceIssue, ...], Field(description="与本计划有关的推算证据异常")
    ]
    account_available_cash: Annotated[
        Decimal | None, Field(description="账户扣除在途预占后的可用现金，单位元，证据不足时为空")
    ]
    account_sellable_shares: Annotated[
        int | None, Field(description="账户扣除在途预占后该证券可卖股数，证据不足时为空")
    ]
    environment: Annotated[TradingEnvironment, Field(description="计划所属交易环境：实盘或模拟")] = "live"


@dataclass(frozen=True)
class Plan:
    """
    确认对象为固定计划，不接受确认时改价、缩量或改主节点。
    """

    plan_id: str
    batch_id: str
    intent_ids: tuple[str, ...]
    main_node_id: str
    position: PositionKey
    side: Side
    limit_price: Decimal
    shares: int
    estimated_fee: Decimal
    fee_rule: FeeRule
    rule: TradeRule
    input_ids: tuple[str, ...]
    generated_at: Annotated[datetime, Field(description="固定计划采用本地交易单元账本与行情事实生成的时间")]
    deadline: datetime
    status: PlanStatus
    reason: str | None
    cycle_id: Annotated[str | None, Field(description="固定计划所属模拟周期，实盘为空")] = None
    environment: Annotated[TradingEnvironment, Field(description="固定计划所属交易环境：实盘或模拟")] = "live"
    deadline_reason: Annotated[str | None, Field(description="固定计划生效截止时间的来源说明")] = None
    action: Annotated[TradeAction, Field(description="主来源原始交易操作：buy、sell 或 rebalance")] = "buy"
    current_shares: Annotated[int, Field(description="规划时本单元该证券当前持仓股数")] = 0
    target_shares: Annotated[int, Field(description="规划时换算得到的目标持仓股数")] = 0
    delta_shares: Annotated[int, Field(description="目标与当前持仓之差（正为买入，负为卖出）")] = 0
    source_node_ids: Annotated[tuple[str, ...], Field(description="合并归入本计划的全部来源交易节点标识")] = ()
    source_actions: Annotated[
        tuple[TradeAction, ...], Field(description="与 intent_ids 一一对应的原始交易操作列表")
    ] = ()
    pricing_source_kind: Annotated[
        PricingSourceKind,
        Field(
            description="限价依据性质：realtime（依赖实时盘口或实时行情）或 frozen（固定价、当日静态参考价或已固定上游字段）"
        ),
    ] = "realtime"
    pricing_observed_at: Annotated[
        datetime | None,
        Field(description="实时定价依据的采集时点；frozen 定价为空"),
    ] = None
    replaced_by_plan_id: Annotated[
        str | None,
        Field(description="被同来源新目标替换后的替代计划身份；未被替换时为空"),
    ] = None
    replaces_plan_id: Annotated[
        str | None,
        Field(description="本计划所替换的同来源旧计划身份；非替换计划时为空"),
    ] = None
    planned_budget: Annotated[
        Decimal | None, Field(description="规划阶段为本笔分配的含费预算（元）；按金额、资金比例或等权缩减时记录")
    ] = None
    shortage_note: Annotated[
        str | None, Field(description="尽量执行时因资金、单股上限、可卖量或等权同比例缩减而调减股数的说明")
    ] = None
    same_day_sellable: Annotated[
        bool, Field(description="买单成交形成的持仓批次是否支持当日卖出（仅确认支持 T+0 的场内 ETF 为真）")
    ] = False


@dataclass(frozen=True)
class OrderActions:
    """
    委托当前允许的用户操作资格（不含瞬时分钟级禁撤窗）；前后端共用单一判定来源。
    """

    can_cancel: Annotated[bool, Field(description="委托自身状态与当日有效资格是否允许申请撤单")] = False
    cancel_blocked_reason: Annotated[str | None, Field(description="不可撤单时的中文原因说明")] = None
    can_query: Annotated[bool, Field(description="是否支持向实盘终端主动查询原单状态")] = False
    can_add_evidence: Annotated[bool, Field(description="是否支持人工补录实盘核对证据")] = False
    is_unknown: Annotated[bool, Field(description="是否处于发送结果未知（跟踪中且 possibly_sent）状态")] = False


@dataclass(frozen=True)
class Order:
    """
    本地原单身份在发送前固定；发送认知、受理、终结和撤单分别表达。
    """

    order_id: str
    plan_id: str
    external_order_id: str | None
    send_state: SendState
    acceptance: Literal["unknown", "accepted", "rejected"]
    termination: OrderTermination
    cancel_state: CancelState
    filled_shares: int
    filled_amount: Decimal
    calculated_fee: Decimal
    reconciliation: OrderReconciliation
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境：实盘或模拟")] = "live"
    effective_at: Annotated[datetime | None, Field(description="模拟委托本地提交生效时间；实盘为空")] = None
    remaining_shares: Annotated[
        int | None,
        Field(description="原单剩余未成交股数；已终结为零，终结状态未知时为空"),
    ] = None
    waiting_reason: Annotated[
        str | None, Field(description="模拟委托尚未终结时的等待或未成交原因；已终结或实盘为空")
    ] = None
    actions: Annotated[OrderActions, Field(description="当前原单可执行的操作资格（不含瞬时分钟级禁撤窗）")] = field(
        default_factory=OrderActions
    )
    security: Annotated[Security | None, Field(description="委托标的证券；投影视图按关联计划填充")] = None
    side: Annotated[Side | None, Field(description="买卖方向；投影视图按关联计划填充")] = None
    unit_id: Annotated[str | None, Field(description="归属交易单元身份；投影视图按关联计划填充")] = None
    planned_shares: Annotated[int | None, Field(description="计划委托股数；投影视图按关联计划填充")] = None
    limit_price: Annotated[Decimal | None, Field(description="委托限价（元/股）；投影视图按关联计划填充")] = None
    trading_date: Annotated[date | None, Field(description="原委托北京交易日；投影视图按原单来源填充")] = None


@dataclass(frozen=True)
class OrderOrigin:
    """
    原单及其对应固定计划、原委托交易日与可选外部合同编号的组合视图。
    """

    order: Order
    plan: Plan
    trading_date: date
    external_order_id: str | None


@dataclass(frozen=True)
class BoundOrigin:
    """
    已绑定外部合同编号的原单来源记录，供终端冻结和活动证据关联本地原单与固定计划。
    """

    trading_date: date
    external_order_id: str
    order_id: str
    plan: Plan


@dataclass(frozen=True)
class PendingResourceRejection:
    """
    等待外层执行资源核对的终端拒单记录，绑定原单与对应固定计划。
    """

    order_id: str
    plan: Plan


@dataclass(frozen=True)
class SimulatedMatchLevel:
    """
    连续竞价单档撮合明细：记录对手盘档位序号、成交价、可见股数、本单前可用股数、成交股数、成交金额与关联成交身份。
    """

    rank: Annotated[int, Field(description="对手盘档位序号（1 至 5）")]
    price: Annotated[Decimal, Field(description="该档实际成交价格（元/股）")]
    visible_shares: Annotated[int, Field(description="本次行情该档可见股数")]
    available_shares: Annotated[int, Field(description="本单撮合前所属单元在该档尚余可用股数")]
    filled_shares: Annotated[int, Field(description="本单在该档成交股数")]
    amount: Annotated[Decimal, Field(description="本单在该档成交金额（元）")]
    fill_id: Annotated[str, Field(description="对应已入账成交的稳定本地身份")]


@dataclass(frozen=True)
class SimulatedMatch:
    """
    模拟委托的一次撮合依据记录；保留生效与行情时间、逐档价量或竞价依据、费用差额、剩余数量与等待原因，不伪造券商证据。
    """

    match_id: Annotated[str, Field(description="本次撮合依据记录的稳定身份")]
    order_id: Annotated[str, Field(description="所属模拟原单身份")]
    mode: Annotated[
        Literal["continuous", "open_auction", "close_auction"], Field(description="撮合类型：连续竞价或开收盘集合竞价")
    ]
    outcome: Annotated[Literal["filled", "partial", "waiting", "skipped"], Field(description="本次撮合结果")]
    update_id: Annotated[str | None, Field(description="所依据的市场行情更新稳定身份；行情不可用时为空")]
    effective_at: Annotated[datetime, Field(description="模拟委托生效时间")]
    observed_at: Annotated[datetime, Field(description="宿主判定该次行情更新的时间")]
    quote_received_at: Annotated[datetime | None, Field(description="所依据行情盘口或竞价的采集时间")]
    quote_source_time: Annotated[datetime | None, Field(description="所依据行情的可靠市场更新时间，缺失时为空")]
    quote_sequence: Annotated[int | None, Field(description="所依据行情的可靠当日递增序号，缺失时为空")]
    levels: Annotated[tuple[SimulatedMatchLevel, ...], Field(description="本次连续竞价逐档成交明细")]
    auction_price: Annotated[Decimal | None, Field(description="集合竞价最终成交价（元/股）；连续竞价为空")] = None
    auction_shares: Annotated[int | None, Field(description="集合竞价最终总成交股数；连续竞价为空")] = None
    filled_shares: Annotated[int, Field(description="本次行情为本单新增的成交股数")] = 0
    filled_amount: Annotated[Decimal, Field(description="本次行情为本单新增的成交金额（元）")] = _ZERO
    fee_delta: Annotated[Decimal, Field(description="本次成交分摊的累计费用差额（元）")] = _ZERO
    cumulative_filled_shares: Annotated[int, Field(description="本次撮合后原单累计成交股数")] = 0
    remaining_shares: Annotated[int, Field(description="本次撮合后原单剩余未成交股数")] = 0
    waiting_reason: Annotated[str | None, Field(description="未全部成交或跳过时的等待原因；全部成交后为空")] = None


@dataclass(frozen=True)
class OrderSummary:
    """
    原单按核对状态与发送结果未知项聚合的计数摘要，避免前端为渲染标签角标并发发起多次分页查询。
    """

    total: Annotated[int, Field(description="全部原单总数")]
    tracking: Annotated[int, Field(description="跟踪中原单数量")]
    needs_evidence: Annotated[int, Field(description="需补证据原单数量")]
    reconciled: Annotated[int, Field(description="已核对原单数量")]
    possibly_sent: Annotated[int, Field(description="跟踪中且发送结果未知的原单数量")]
    refreshed_at: Annotated[datetime, Field(description="摘要统计时间")]


@dataclass(frozen=True)
class PlanCancellationConflict(Problem):
    """
    拒绝取消计划时的状态。已有原单时附上事务内读到的原单，以便按原身份继续核对。
    """

    order: Annotated[Order | None, Field(description="已经取得发送资格的原单及当前核对进度")] = None


@dataclass(frozen=True)
class Fill:
    """
    成交证据的 fill_id 是凭证上的券商成交编号原文，保留前导零。
    """

    fill_id: Annotated[str, Field(description="券商成交编号原文，保留前导零")]
    order_id: str
    external_order_id: str
    trading_date: date
    shares: int
    amount: Decimal
    occurred_at: Annotated[datetime | None, Field(description="终端记录的实际成交发生时刻；旧证据或模拟成交可为空")] = (
        field(default=None, kw_only=True)
    )


@dataclass(frozen=True)
class BookedFill(Fill):
    """
    已入账成交：fill_id 为稳定本地复合身份；broker_fill_id 保留原始券商编号。
    """

    fill_id: Annotated[str, Field(description="已入账成交的稳定本地身份")]
    broker_fill_id: Annotated[str, Field(description="券商凭证上的成交编号原文")]


@dataclass(frozen=True)
class FillRecord:
    """
    面向全局成交记录与总览最近成交的已入账成交视图；合并成交明细、原单、计划、批次与账本费用，不混入实盘外部人工成交。
    """

    fill_id: Annotated[str, Field(description="已入账成交的稳定本地身份")]
    broker_fill_id: Annotated[str, Field(description="券商凭证成交编号原文；模拟成交留空")]
    order_id: Annotated[str, Field(description="所属本地原单身份")]
    plan_id: Annotated[str, Field(description="所属固定计划身份")]
    batch_id: Annotated[str, Field(description="所属交易批次身份")]
    workflow_id: Annotated[str, Field(description="所属交易工作流身份")]
    run_id: Annotated[str, Field(description="所属工作流轮次身份")]
    main_node_id: Annotated[str, Field(description="生成该计划的主买卖节点身份")]
    cycle_id: Annotated[str | None, Field(description="所属模拟周期身份；实盘为空")]
    environment: Annotated[TradingEnvironment, Field(description="成交所属交易环境：实盘或模拟")]
    position: Annotated[PositionKey, Field(description="成交归属的交易单元与证券")]
    side: Annotated[Side, Field(description="买卖方向")]
    trading_date: Annotated[date, Field(description="成交北京交易日")]
    filled_at: Annotated[
        datetime | None, Field(description="成交事实发生时刻；旧实盘证据缺少该时刻时回退到首次观察时间")
    ]
    shares: Annotated[int, Field(description="本次成交股数")]
    price: Annotated[Decimal, Field(description="本次成交均价（元/股），按成交金额除以股数计算")]
    amount: Annotated[Decimal, Field(description="本次成交金额（元）")]
    fee: Annotated[Decimal, Field(description="本次成交分摊的累计费用增量（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class TerminalOrderEvidence:
    """
    一次可追查的原单证据。只有已证实的状态/成交可用于释放或记账，不接受费用补证。
    """

    evidence_id: str
    order_id: str
    external_order_id: str | None
    observed_at: datetime
    trading_date: date
    source_reference: str
    fact: Literal["not_sent", "terminal_received", "accepted", "rejected", "filled", "remainder_cancelled", "unknown"]
    cumulative_shares: int | None
    cancelled_shares: int | None
    fills: tuple[Fill, ...]
    cumulative_amount: Annotated[
        Decimal | None, Field(description="与累计股数对应的券商累计成交金额（元）；未知留空")
    ] = None
    resource_rejected: Annotated[bool, Field(description="终端已证实按资金或数量不足拒单")] = False

    def reported_cumulative_point(self) -> tuple[int, Decimal] | None:
        """
        返回本份证据同时报告的累计成交股数与金额二元组；任一缺失时返回 None。
        """
        if self.cumulative_shares is None or self.cumulative_amount is None:
            return None
        return self.cumulative_shares, self.cumulative_amount


@dataclass(frozen=True)
class OrderFillNotification:
    """
    原单逐笔成交落盘后的生命周期通知，供事件驱动入口按稳定成交身份去重入队。
    """

    order_id: str
    plan: Plan
    workflow_id: str
    node_ids: tuple[str, ...]
    fill: BookedFill
    is_first_fill: bool
    cumulative_filled_shares: int
    cumulative_filled_amount: Decimal
    event_time: datetime
    duplicate: bool = False


@dataclass(frozen=True)
class OrderTerminalNotification:
    """
    原单核清进入终结态后的生命周期通知，供事件驱动入口按稳定原单身份去重入队。
    """

    order: Order
    plan: Plan
    workflow_id: str
    node_ids: tuple[str, ...]
    event_time: datetime
    duplicate: bool = False


type OrderLifecycleNotification = OrderFillNotification | OrderTerminalNotification


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class OrderEventFacts:
    """
    委托成交或终结事件发生时固定下来的原单与成交事实；零成交终结时成交均价为空（不可计算）。
    """

    event_kind: Annotated[OrderEventKind, Field(description="触发本次事件的委托事件类型")]
    order_id: Annotated[str, Field(description="工作台原单稳定身份")]
    plan_id: Annotated[str, Field(description="来源固定计划身份")]
    source_workflow_id: Annotated[str, Field(description="发起该委托的工作流标识")]
    source_node_id: Annotated[str, Field(description="发起该委托的主交易节点标识")]
    unit_id: Annotated[str, Field(description="委托所属交易单元标识")]
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境")]
    side: Annotated[Side, Field(description="委托买卖方向")]
    security: Annotated[Security, Field(description="委托标的证券")]
    event_time: Annotated[datetime, Field(description="事件发生的原始时刻")]
    source_node_ids: Annotated[tuple[str, ...], Field(description="参与合并该计划的全部交易节点标识")] = ()
    termination: Annotated[str | None, Field(description="终结事件对应的终结类型；逐笔成交时为空")] = None
    fill_id: Annotated[str | None, Field(description="逐笔或首次成交对应的成交稳定身份；终结事件为空")] = None
    fill_price: Annotated[Decimal | None, Field(description="本笔成交价格（元/股）；终结事件为空")] = None
    fill_shares: Annotated[int | None, Field(description="本笔成交股数；终结事件为空")] = None
    fill_amount: Annotated[Decimal | None, Field(description="本笔成交金额（元）；终结事件为空")] = None
    cumulative_filled_shares: Annotated[int | None, Field(description="原单累计成交股数")] = None
    cumulative_filled_amount: Annotated[Decimal | None, Field(description="原单累计成交金额（元）")] = None
    average_fill_price: Annotated[
        Decimal | None,
        Field(description="原单累计成交均价（元/股）；零成交时为空（不可计算）"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class OpenOrderSnapshot:
    """
    未终结在途委托的结构化只读快照；合并原单进度、固定计划、所属工作流与提交时刻，供交易事实与在途撤单共用。
    """

    order_id: Annotated[str, Field(description="本地原单稳定身份")]
    plan_id: Annotated[str, Field(description="对应固定计划身份")]
    workflow_id: Annotated[str, Field(description="来源工作流身份")]
    source_node_id: Annotated[str, Field(description="来源交易节点身份")]
    unit_id: Annotated[str, Field(description="所属交易单元身份")]
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境")]
    cycle_id: Annotated[str | None, Field(description="模拟周期身份；实盘为空")]
    security: Annotated[Security, Field(description="委托证券")]
    side: Annotated[Side, Field(description="买卖方向")]
    order_price: Annotated[Decimal, Field(description="委托限价（元/股）")]
    order_shares: Annotated[int, Field(description="申报股数")]
    filled_shares: Annotated[int, Field(description="已成交股数")]
    remaining_shares: Annotated[int, Field(description="当前未成交余量股数")]
    submitted_at: Annotated[datetime, Field(description="委托提交或本地生效时刻")]
    status: Annotated[str, Field(description="委托当前状态摘要")]
    reconciliation: Annotated[OrderReconciliation, Field(description="原单证据核对进度")]
    termination: Annotated[
        OrderTermination,
        Field(description="原单终结状态；remainder_cancelled 表示已成交部分保留且余量已撤销"),
    ]
    cancel_state: Annotated[
        CancelState,
        Field(description="最近撤单请求状态；确认撤单仅释放未成交余量"),
    ]


@dataclass(frozen=True)
class FunnelPlanRow:
    """
    执行漏斗与滑点分析所需的精简固定计划及关联原单记录，避免全表反序列化。
    """

    plan_id: str
    batch_id: str
    workflow_id: str
    unit_id: str
    cycle_id: str | None
    side: Side
    status: PlanStatus
    reason: str | None
    replaced_by_plan_id: str | None
    confirmation: Literal["manual", "auto"]
    limit_price: Decimal
    shares: int
    generated_at: datetime
    order_id: str | None
    order_termination: str | None
    order_reconciliation: str | None
    order_filled_shares: int
    order_filled_amount: Decimal


@dataclass(frozen=True)
class ExecutionFunnelRaw:
    """
    执行转化漏斗与滑点统计的原始聚合数据集。
    """

    intent_count: int
    skipped_intent_count: int
    skip_reason_counts: tuple[tuple[str, int], ...]
    plans: tuple[FunnelPlanRow, ...]


@dataclass(frozen=True)
class RunTradeEvidence:
    """
    指定工作流轮次在执行域中的只读交易证据聚合：供运行追溯回放与保留策略保护使用。
    """

    plans: tuple[Plan, ...] = ()
    skips: tuple[tuple[Intent, PlanningSkip], ...] = ()
    orders: tuple[tuple[Plan, Order], ...] = ()
    fills: tuple[tuple[Plan, BookedFill], ...] = ()
    protected_securities: frozenset[tuple[str, str]] = frozenset()


def _unset_slippage_value() -> Decimal:
    return cast(Decimal, None)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestMatchingConfig:
    """
    回测撮合模式、缺分笔降级策略、滑点与成交量参与比例上限配置。
    """

    matching_mode: Annotated[
        BacktestMatchingMode,
        Field(description="回测撮合模式：standard 标准模式（分钟行情），fine 精细模式（按需历史分笔）"),
    ] = "standard"
    fine_fallback: Annotated[
        BacktestFineFallback,
        Field(description="精细模式缺失历史分笔时的处理策略：downgrade 自动降级至标准模式，strict 标记委托失败"),
    ] = "downgrade"
    slippage_mode: Annotated[
        BacktestSlippageMode,
        Field(description="滑点单位：ticks 按最小报价单位跳数，bps 按基点（万分之一）"),
    ] = "ticks"
    slippage_value: Annotated[
        Decimal,
        Field(
            default_factory=_unset_slippage_value,
            ge=0,
            description="单边滑点数值，非负；省略时标准模式默认 1 跳，精细模式默认 0 跳",
        ),
    ] = field(default_factory=_unset_slippage_value)
    volume_participation_cap: Annotated[
        Decimal | None,
        Field(description="单步可成交量占市场成交量的比例上限（0 < cap <= 1，如 0.25 表示 25%）；为空表示不限"),
    ] = Decimal("0.25")

    @model_validator(mode="before")
    @classmethod
    def _resolve_default_slippage(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("slippage_value") is None:
            mode = data.get("matching_mode", "standard")
            return {**data, "slippage_value": Decimal(0) if mode == "fine" else Decimal(1)}
        return data

    def __post_init__(self) -> None:
        if self.slippage_value is None:
            object.__setattr__(
                self,
                "slippage_value",
                Decimal(0) if self.matching_mode == "fine" else Decimal(1),
            )


class TradeStats(Form):
    """
    逐笔卖出成交或按卖出原单合并后的平仓绩效。持平样本计入胜率分母并中断连续盈亏。
    """

    count: int = Field(description="平仓样本数")
    win_count: int = Field(description="净收益大于零的样本数")
    loss_count: int = Field(description="净收益小于零的样本数")
    flat_count: int = Field(default=0, description="净收益等于零的样本数")
    win_rate: Decimal | None = Field(default=None, description="盈利样本占全部样本的比例；无样本时为空")
    realized_pnl: Decimal = Field(description="扣除买卖费用的已实现净收益合计（元）")
    avg_pnl: Decimal | None = Field(default=None, description="样本平均净收益（元）；无样本时为空")
    avg_return: Decimal | None = Field(default=None, description="平均收益率比例；剔除成本非正的样本")
    profit_loss_ratio: Decimal | None = Field(
        default=None, description="平均盈利额除以平均亏损额绝对值；缺少盈利或亏损样本时为空"
    )
    profit_factor: Decimal | None = Field(default=None, description="盈利额合计除以亏损额合计绝对值；无亏损样本时为空")
    avg_win: Decimal | None = Field(default=None, description="盈利样本平均净收益（元）")
    avg_loss: Decimal | None = Field(default=None, description="亏损样本平均净收益（元，负数）")
    avg_win_return: Decimal | None = Field(default=None, description="盈利样本中可计算的平均收益率比例")
    avg_loss_return: Decimal | None = Field(default=None, description="亏损样本中可计算的平均收益率比例")
    best_pnl: Decimal | None = Field(default=None, description="最大样本净收益（元）；无样本时为空")
    worst_pnl: Decimal | None = Field(default=None, description="最小样本净收益（元）；无样本时为空")
    max_win_streak: int = Field(description="最大连续盈利样本数")
    max_loss_streak: int = Field(description="最大连续亏损样本数")
    current_streak: int = Field(default=0, description="当前连续盈亏数，正数为连盈，负数为连亏，持平或无样本为零")
    avg_holding_days: Decimal | None = Field(default=None, description="有持有天数记录的样本平均持有交易日数")
    avg_win_holding_days: Decimal | None = Field(default=None, description="盈利样本中可计算的平均持有交易日数")
    avg_loss_holding_days: Decimal | None = Field(default=None, description="亏损样本中可计算的平均持有交易日数")


class FeeStats(Form):
    """
    统计范围内买卖成交的费用与费用效率，最低佣金按有成交的原单判断。
    """

    total_fees: Decimal = Field(description="累计交易费用（元）")
    total_turnover: Decimal = Field(default=_ZERO, description="买卖总成交金额（元）")
    fee_drag_ratio: Decimal | None = Field(
        default=None, description="累计费用除以逐笔盈利平仓净收益合计；无盈利平仓时为空"
    )
    fee_turnover_bps: Decimal | None = Field(
        default=None, description="累计费用占总成交额的基点数（bps）；零成交额时为空"
    )
    min_commission_ratio: Decimal | None = Field(
        default=None, description="按原单累计成交额计算的佣金低于最低佣金的原单占有成交原单的比例；无成交时为空"
    )


class ExecutionStats(Form):
    """
    按已提交原单统计数量成交率和原单成交率，部分成交也计入有成交原单数。
    """

    submitted_order_count: int = Field(description="已提交形成原单总数")
    any_filled_order_count: int = Field(default=0, description="已有部分或全部成交的原单数，含仍在途的原单")
    fully_filled_count: int = Field(default=0, description="累计成交数量达到委托数量的原单数")
    partial_count: int = Field(default=0, description="已有成交且累计成交数量小于委托数量的原单数，含在途和已撤余量")
    unfilled_count: int = Field(default=0, description="累计成交数量为零的原单数")
    mean_completion_rate: Decimal | None = Field(
        default=None, description="各原单成交数量占其委托数量比例的等权平均值；无有效委托数量时为空"
    )
    fill_rate: Decimal | None = Field(
        default=None, description="累计成交数量占已提交原单总委托数量的比例；无委托数量时为空"
    )
    order_fill_rate: Decimal | None = Field(default=None, description="有成交原单占已提交原单的比例；无原单时为空")


class OverviewPerformanceSummary(FeeStats):
    """
    总览交易数据分析核心绩效汇总；涵盖综合收益、今日盈亏、资金仓位结构、胜率、赔率与盈亏比、回撤、连胜连亏与费用效率。
    全部比例类字段统一采用 0..1 比例口径（如 0.15 表示 15%）。
    """

    realized_pnl: Decimal = Field(description="选定范围内已实现净收益（元，已扣买卖费用，排除资金调整）")
    unrealized_pnl: Decimal | None = Field(
        default=None, description="当前活跃持仓浮动盈亏（元）；无持仓为 0，缺行情时为空"
    )
    unrealized_return: Decimal | None = Field(
        default=None, description="当前活跃持仓浮动收益率比例（0..1 口径，如 0.05 表示 +5%）；零成本或缺行情时为空"
    )
    total_pnl: Decimal | None = Field(default=None, description="综合总收益（已实现加当前浮盈亏，元）；缺行情时为空")
    today_realized_pnl: Decimal = Field(default=_ZERO, description="北京时间今日平仓已实现净收益（元）")
    today_holding_pnl: Decimal | None = Field(
        default=None,
        description="当前活跃持仓今日盈亏（元，昨仓按现价减昨收计算，今买按现价减含费成本计算）；无持仓为 0，缺行情或昨收时为空",
    )
    today_pnl: Decimal | None = Field(
        default=None, description="北京时间今日盈亏合计（今日平仓已实现加当前持仓今日盈亏，元）；缺行情或昨收时为空"
    )
    today_pnl_reason: str | None = Field(default=None, description="今日盈亏不可计算时的中文原因")
    total_cash: Decimal = Field(default=_ZERO, description="当前筛选范围内活跃交易单元现金合计（元）")
    reserved_cash: Decimal = Field(default=_ZERO, description="当前筛选范围内在途买单预占现金合计（元）")
    total_equity: Decimal | None = Field(
        default=None, description="当前筛选范围内总资产（总现金加当前持仓市值，元）；缺行情时为空"
    )
    position_ratio: Decimal | None = Field(
        default=None, description="整体仓位占比比例（当前持仓总市值除以总资产，0..1）；缺行情或零资产时为空"
    )
    occupied_holding_quota: int = Field(default=0, description="当前筛选范围内已占用持股名额合计")
    max_holding_quota: int = Field(default=0, description="当前筛选范围内持股名额上限合计")
    quota_utilization: Decimal | None = Field(default=None, description="持股名额占用率比例（0..1）；无名额上限时为空")
    top3_concentration: Decimal | None = Field(
        default=None, description="前三大持仓市值占当前持仓总市值比例（0..1）；无持仓或缺行情时为空"
    )
    mixed_environments: bool = Field(default=False, description="当前筛选范围是否同时包含实盘与模拟活跃单元")
    total_return: Decimal | None = Field(
        default=None, description="累计收益率比例（0..1 口径，仅在筛选范围具备明确周期本金基准时计算）"
    )
    order_stats: TradeStats = Field(description="同一卖出原单的成交合并后，按最后一笔成交顺序统计的平仓绩效")
    buy_count: int = Field(description="选定范围内历史买入笔数")
    sell_count: int = Field(description="选定范围内卖出平仓笔数")
    trade_count: int = Field(description="选定范围内交易总笔数（买入加卖出）")
    win_count: int = Field(description="盈利平仓笔数（净收益大于零）")
    loss_count: int = Field(description="亏损平仓笔数（净收益小于零）")
    flat_count: int = Field(description="持平平仓笔数（净收益等于零）")
    trade_win_rate: Decimal | None = Field(default=None, description="平仓胜率比例（0..1）；无平仓时为空")
    avg_trade_pnl: Decimal | None = Field(default=None, description="每笔平均平仓净收益（元）；无平仓时为空")
    avg_trade_return: Decimal | None = Field(
        default=None, description="每笔平均平仓收益率比例（0..1 口径）；无可计算平仓时为空"
    )
    profit_factor: Decimal | None = Field(
        default=None, description="利润因子（总盈利额除以总亏损额绝对值）；无亏损平仓时为空"
    )
    profit_loss_ratio: Decimal | None = Field(
        default=None, description="单笔盈亏比（单笔均盈除以单笔均亏绝对值）；缺少盈利或亏损样本时为空"
    )
    avg_win: Decimal | None = Field(default=None, description="单笔盈利平仓平均收益（元）；无盈利平仓时为空")
    avg_loss: Decimal | None = Field(default=None, description="单笔亏损平仓平均亏损（元，负数）；无亏损平仓时为空")
    avg_win_return: Decimal | None = Field(
        default=None, description="盈利平仓平均收益率比例（0..1 口径）；无盈利样本时为空"
    )
    avg_loss_return: Decimal | None = Field(
        default=None, description="亏损平仓平均收益率比例（0..1 口径，负数）；无亏损样本时为空"
    )
    expectancy_return: Decimal | None = Field(
        default=None, description="单笔期望收益率比例（0..1 口径）；无可计算平仓时为空"
    )
    best_trade_pnl: Decimal | None = Field(default=None, description="单笔最大平仓收益（元）；无平仓时为空")
    worst_trade_pnl: Decimal | None = Field(default=None, description="单笔最小平仓收益（元）；无平仓时为空")
    max_drawdown_amount: Decimal = Field(description="选定范围内累计已实现收益曲线最大回撤金额（元，非负）")
    max_drawdown: Decimal | None = Field(
        default=None, description="累计已实现收益曲线最大回撤比例（0..1，非负，需具备明确周期本金基准）"
    )
    max_drawdown_days: int = Field(default=0, description="最大回撤持续交易点数（从峰值至谷底或尚未修复）")
    current_drawdown_amount: Decimal = Field(
        default=_ZERO, description="当前距历史峰值的回撤金额（元，0 表示创新高或无回撤）"
    )
    max_win_streak: int = Field(default=0, description="最大连续盈利平仓笔数")
    max_loss_streak: int = Field(default=0, description="最大连续亏损平仓笔数")
    current_streak: int = Field(default=0, description="当前连续盈亏状态（正数为连盈，负数为连亏，0 为无或持平）")
    avg_holding_days: Decimal | None = Field(default=None, description="已平仓平均持有自然日天数；无可用记录时为空")
    avg_holding_trading_days: Decimal | None = Field(
        default=None, description="已平仓平均持有交易日数（按 XSHG 交易日历）；无可用记录时为空"
    )
    open_holding_count: int = Field(description="当前活跃持仓只数（按单元与证券去重）")
    open_cost: Decimal = Field(description="当前活跃持仓含费总成本（元）")
    open_market_value: Decimal | None = Field(
        default=None, description="当前活跃持仓总市值（元）；无持仓为 0，缺行情时为空"
    )
    valuation_reason: str | None = Field(
        default=None, description="部分持仓缺少有效现价导致浮盈亏或总收益未知时的中文原因"
    )


class OverviewDailyPnl(Form):
    """
    按交易日聚合的已实现盈亏、累计收益曲线、回撤与成交活跃度节点。
    """

    trading_date: date = Field(description="北京时间交易日")
    realized_pnl: Decimal = Field(description="当日已实现净收益（元）")
    cumulative_pnl: Decimal = Field(description="截至当日的累计已实现净收益（元）")
    drawdown_amount: Decimal = Field(description="截至当日距历史峰值的回撤金额（元，非负）")
    drawdown_ratio: Decimal | None = Field(
        default=None, description="截至当日距峰回撤比例（0..1，非负，具备明确本金基准时计算）"
    )
    cumulative_return: Decimal | None = Field(
        default=None, description="截至当日累计已实现收益率比例（0..1 口径，具备明确本金基准时计算）"
    )
    buy_count: int = Field(description="当日买入笔数")
    sell_count: int = Field(description="当日平仓卖出笔数")
    win_count: int = Field(default=0, description="当日盈利平仓笔数")
    loss_count: int = Field(default=0, description="当日亏损平仓笔数")
    turnover: Decimal = Field(default=_ZERO, description="当日买卖总成交额（元）")
    fees: Decimal = Field(description="当日累计交易费用（元）")


class OverviewBucketStat(Form):
    """
    单一分桶维度（收益率区间、持有交易日、买卖时段、星期）的交易统计。
    """

    key: str = Field(description="分桶稳定标识")
    label: str = Field(description="分桶中文展示标签")
    count: int = Field(description="该分桶内平仓样本笔数")
    win_count: int = Field(description="盈利笔数")
    loss_count: int = Field(description="亏损笔数")
    win_rate: Decimal | None = Field(default=None, description="胜率比例（0..1）；无样本时为空")
    total_pnl: Decimal = Field(description="该分桶累计已实现净收益（元）")
    avg_pnl: Decimal | None = Field(default=None, description="该分桶单笔平均净收益（元）")
    avg_return: Decimal | None = Field(default=None, description="该分桶单笔平均收益率比例（0..1 口径）")


class OverviewMonthlyPnl(Form):
    """
    按自然月汇总的已实现盈亏、胜率、成交额与费用。
    """

    month: str = Field(description="统计月份（YYYY-MM）")
    realized_pnl: Decimal = Field(description="当月已实现净收益（元）")
    fees: Decimal = Field(description="当月累计交易费用（元）")
    buy_count: int = Field(description="当月买入笔数")
    sell_count: int = Field(description="当月平仓卖出笔数")
    win_count: int = Field(description="当月盈利平仓笔数")
    loss_count: int = Field(description="当月亏损平仓笔数")
    win_rate: Decimal | None = Field(default=None, description="当月平仓胜率比例（0..1）")
    turnover: Decimal = Field(description="当月买卖总成交额（元）")


class OverviewDistributions(Form):
    """
    总览二阶段多维行为与时间分布汇总（收益率直方图、持有期分桶、买入时段、星期与月度汇总）。
    """

    return_buckets: tuple[OverviewBucketStat, ...] = Field(description="单笔平仓收益率区间分布")
    holding_days_buckets: tuple[OverviewBucketStat, ...] = Field(description="按持有交易日数分桶表现")
    session_buckets: tuple[OverviewBucketStat, ...] = Field(description="按买入成交时段分桶表现")
    weekday_buckets: tuple[OverviewBucketStat, ...] = Field(description="按买入星期（周一至周五）表现")
    monthly_pnl: tuple[OverviewMonthlyPnl, ...] = Field(description="按月份升序排列的盈亏汇总")


class OverviewSkipReasonStat(Form):
    """
    规划阶段交易意图跳过原因统计项。
    """

    reason: str = Field(description="未生成固定计划的原因说明")
    count: int = Field(description="该原因跳过次数")
    share_ratio: Decimal = Field(description="占全部跳过意图次数的比例（0..1）")


class OverviewConfirmationStat(Form):
    """
    人工确认与自动确认两类计划的执行与平仓绩效对比。
    """

    mode: Literal["manual", "auto"] = Field(description="确认方式：manual 人工确认，auto 自动确认")
    plan_count: int = Field(description="生成的固定计划数")
    submitted_count: int = Field(description="提交形成原单数")
    filled_order_count: int = Field(description="有实际成交的原单数")
    closed_trade_count: int = Field(description="归属该确认方式的平仓笔数")
    win_rate: Decimal | None = Field(default=None, description="平仓胜率比例（0..1）")
    realized_pnl: Decimal = Field(description="归属已实现净收益（元）")


class OverviewExecutionFunnel(ExecutionStats):
    """
    信号意图到固定计划、原单提交与最终成交的执行转化漏斗及滑点质量统计。
    """

    intent_count: int = Field(description="工作流产生的交易意图总数")
    skipped_intent_count: int = Field(description="规划阶段跳过未生成计划的意图数")
    plan_count: int = Field(description="生成的固定计划总数")
    pending_plan_count: int = Field(description="当前仍待确认或等待证据的未发计划数")
    expired_plan_count: int = Field(description="超期失效计划数")
    cancelled_plan_count: int = Field(description="人工取消计划数")
    replaced_plan_count: int = Field(description="被同来源新目标替换的旧计划数")
    other_invalid_plan_count: int = Field(description="其他原因失效计划数")
    filled_order_count: int = Field(description="终结状态为全部成交的原单数")
    partial_cancelled_order_count: int = Field(description="部分成交且余量已撤原单数")
    rejected_order_count: int = Field(description="废单、拒单或确认未发原单数")
    open_order_count: int = Field(description="仍在途或尚未核清原单数")
    avg_slippage_bps: Decimal | None = Field(
        default=None, description="平均成交滑点（bps，正数表示不利滑点，负数表示优于限价改善）"
    )
    buy_slippage_bps: Decimal | None = Field(default=None, description="买入平均成交滑点（bps）")
    sell_slippage_bps: Decimal | None = Field(default=None, description="卖出平均成交滑点（bps）")
    slippage_sample_count: int = Field(description="参与滑点统计的有成交原单数")
    top_skip_reasons: tuple[OverviewSkipReasonStat, ...] = Field(description="规划跳过原因 Top 排行")
    confirmation_stats: tuple[OverviewConfirmationStat, ...] = Field(description="人工确认与自动确认执行对比")


class OverviewOpenPosition(Form):
    """
    按交易单元与证券合并的当前活跃持仓实时估值与今日盈亏明细。
    """

    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="持仓证券")
    board: str = Field(description="所属市场板块中文名")
    shares: int = Field(description="当前总持仓股数")
    sellable_shares: int = Field(description="当前可卖股数（扣除 T+1 当日买入与在途卖单预占）")
    cost_price: Decimal = Field(description="含费加权持仓成本价（元/股，三位小数）")
    cost: Decimal = Field(description="含费总持仓成本（元）")
    last_price: Decimal | None = Field(default=None, description="最新行情价（元）；缺行情时为空")
    previous_close: Decimal | None = Field(default=None, description="有效昨收参考价（元）；缺行情时为空")
    change_rate: Decimal | None = Field(default=None, description="当日涨跌幅比例（0..1 口径）；缺行情时为空")
    market_value: Decimal | None = Field(default=None, description="当前持仓市值（元）；缺行情时为空")
    position_weight: Decimal | None = Field(
        default=None, description="占当前筛选范围总持仓市值比例（0..1）；缺行情时为空"
    )
    today_pnl: Decimal | None = Field(default=None, description="该持仓今日盈亏（元）；缺现价或昨收时为空")
    unrealized_pnl: Decimal | None = Field(default=None, description="该持仓累计浮动盈亏（元）；缺行情时为空")
    unrealized_return: Decimal | None = Field(
        default=None, description="该持仓累计浮动收益率比例（0..1 口径）；缺行情时为空"
    )
    earliest_bought_date: date = Field(description="尚有剩余份额的最早买入交易日")
    holding_days: int = Field(description="自然日持有天数")
    holding_trading_days: int | None = Field(default=None, description="交易日持有天数（按 XSHG 日历）")
    lot_count: int = Field(description="合并包含的活动持仓批次数")
    workflow_id: str | None = Field(default=None, description="最近买入来源工作流身份；外部分配持仓为空")
    workflow_name: str | None = Field(default=None, description="最近买入来源工作流名称")
    valuation_reason: str | None = Field(default=None, description="缺行情导致估值未知时的中文原因")


class OverviewClosedTrade(Form):
    """
    单笔卖出平仓收益明细；按 FIFO 成本精确核算净收益、收益率、持有交易日与来源工作流节点。
    """

    fill_id: str = Field(description="本地成交稳定身份")
    order_id: str = Field(description="所属本地原单身份")
    plan_id: str = Field(description="关联固定计划身份")
    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="成交证券")
    board: str = Field(default="", description="所属市场板块中文名")
    trading_date: date = Field(description="卖出成交交易日（北京时间）")
    buy_date: date | None = Field(default=None, description="对应 FIFO 买入交易日；源自外部调拨仓位时为空")
    holding_days: int | None = Field(default=None, description="持有自然日天数；无买入日时为空")
    holding_trading_days: int | None = Field(default=None, description="持有交易日数（按 XSHG 日历）；不可计算时为空")
    buy_workflow_id: str | None = Field(default=None, description="对应最早 FIFO 买入批次的来源工作流身份")
    buy_workflow_name: str | None = Field(default=None, description="对应买入来源工作流名称")
    sell_workflow_id: str | None = Field(default=None, description="触发卖出的工作流身份")
    sell_workflow_name: str | None = Field(default=None, description="触发卖出的工作流名称")
    sell_node_id: str | None = Field(default=None, description="触发卖出的主交易节点标识")
    sell_node_name: str | None = Field(default=None, description="触发卖出的主交易节点名称")
    shares: int = Field(description="卖出股数")
    cost: Decimal = Field(description="已售份额含费买入成本（元）")
    proceeds: Decimal = Field(description="扣除卖出费用后的卖出净额（元）")
    fee: Decimal = Field(description="本次卖出交易费用（元）")
    realized_pnl: Decimal = Field(description="本笔平仓净收益（元）")
    return_rate: Decimal | None = Field(default=None, description="本笔平仓收益率比例（0..1 口径）；零成本时为空")


class OverviewBuyPerformance(Form):
    """
    历史买入批次的完整归因收益视图；追踪每笔买入的已卖出落袋收益、剩余持仓浮盈亏、总收益、持有交易日与来源工作流。
    """

    fill_id: str = Field(description="买入成交稳定身份")
    order_id: str = Field(description="买入原单身份")
    plan_id: str = Field(description="买入计划身份")
    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="买入证券")
    board: str = Field(default="", description="所属市场板块中文名")
    workflow_id: str | None = Field(default=None, description="来源工作流身份")
    workflow_name: str | None = Field(default=None, description="来源工作流名称")
    main_node_id: str | None = Field(default=None, description="来源买入节点标识")
    main_node_name: str | None = Field(default=None, description="来源买入节点名称")
    bought_date: date = Field(description="买入成交交易日（北京时间）")
    bought_shares: int = Field(description="原始买入股数")
    avg_buy_price: Decimal = Field(description="含费买入均价（元/股，三位小数）")
    bought_cost: Decimal = Field(description="原始含费买入总成本（元）")
    status: Literal["open", "partial", "closed"] = Field(description="该笔买入当前状态：持仓中、部分卖出或已清仓")
    sold_shares: int = Field(description="截至目前已卖出股数")
    remaining_shares: int = Field(description="当前仍持有股数")
    last_price: Decimal | None = Field(default=None, description="当前现价（元）；已清仓或缺行情时为空")
    holding_days: int = Field(description="持有自然日天数（已清仓计至最后卖出日，未清仓计至今日）")
    holding_trading_days: int | None = Field(default=None, description="持有交易日数（按 XSHG 日历）")
    realized_pnl: Decimal = Field(description="已卖出部分落袋净收益（元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="剩余持仓浮动盈亏（元）；已清仓为 0，缺行情时为空")
    total_pnl: Decimal | None = Field(default=None, description="该笔买入总收益（已实现加浮盈亏，元）；缺行情时为空")
    return_rate: Decimal | None = Field(
        default=None, description="该笔买入综合收益率比例（0..1 口径）；缺行情或零成本时为空"
    )
    valuation_reason: str | None = Field(default=None, description="剩余持仓缺现价时的中文原因")


class OverviewAttributionRow(Form):
    """
    统一的多维收益归因行（支持按交易单元、工作流、交易节点、证券标的、市场板块聚合）。
    """

    dimension: OverviewAttributionDimension = Field(description="归因维度")
    key: str = Field(description="归因项稳定唯一键")
    label: str = Field(description="归因项主展示名称")
    sublabel: str | None = Field(default=None, description="归因项辅助说明（如所属工作流、板块涨跌幅或代码）")
    unit_id: str | None = Field(default=None, description="关联交易单元身份（unit 维度）")
    workflow_id: str | None = Field(default=None, description="关联工作流身份（workflow/node 维度）")
    node_id: str | None = Field(default=None, description="关联节点标识（node 维度）")
    environment: TradingEnvironment | None = Field(default=None, description="交易环境（unit 维度）")
    security: Security | None = Field(default=None, description="关联证券标的（security 维度）")
    buy_count: int = Field(description="选定范围内买入笔数")
    sell_count: int = Field(description="选定范围内平仓卖出笔数")
    win_count: int = Field(description="盈利平仓笔数")
    loss_count: int = Field(description="亏损平仓笔数")
    win_rate: Decimal | None = Field(default=None, description="平仓胜率比例（0..1）；无平仓时为空")
    profit_factor: Decimal | None = Field(default=None, description="利润因子；无亏损样本时为空")
    avg_return: Decimal | None = Field(default=None, description="平仓平均收益率比例（0..1 口径）")
    realized_pnl: Decimal = Field(description="已实现净收益（元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="当前持仓浮动盈亏（元）；缺行情或不适用时为空")
    total_pnl: Decimal | None = Field(default=None, description="综合收益（元）；缺行情时为空")
    total_fees: Decimal = Field(description="累计交易费用（元）")
    turnover: Decimal = Field(description="累计成交金额（元）")
    open_positions: int = Field(description="当前活跃持仓只数")
    valuation_reason: str | None = Field(default=None, description="因缺行情导致浮盈亏未知时的中文原因")


class OverviewFilterOption(Form):
    """
    总览下钻筛选下拉项（活跃交易单元或工作流）。
    """

    id: str = Field(description="筛选对象稳定身份")
    name: str = Field(description="展示名称")
    environment: TradingEnvironment | None = Field(default=None, description="交易单元所属环境；工作流为空")


class OverviewFilterOptions(Form):
    """
    总览当前可选的下钻筛选目录。
    """

    units: tuple[OverviewFilterOption, ...] = Field(description="当前环境范围内活跃交易单元列表")
    workflows: tuple[OverviewFilterOption, ...] = Field(description="可选工作流列表")


class OverviewDetailTotals(Form):
    """
    总览各分页明细视图在当前筛选条件下的完整记录总数，供前端标签角标展示而不加载全量行。
    """

    open_positions: int = Field(description="当前合并活跃持仓总数")
    buy_records: int = Field(description="选定范围内历史买入记录总数")
    closed_trades: int = Field(description="选定范围内平仓交易记录总数")
    units: int = Field(description="交易单元归因条目总数")
    workflows: int = Field(description="工作流归因条目总数")
    nodes: int = Field(description="交易节点归因条目总数")
    securities: int = Field(description="证券标的归因条目总数")
    boards: int = Field(description="市场板块归因条目总数")


class AllocateLot(Form):
    """
    已有持仓归属须提供可核对的原始批次依据。
    """

    security: Security = Field(description="证券身份")
    shares: int = Field(gt=0, description="分配股数")
    bought: date = Field(description="买入成交日")
    amount: Decimal = Field(description="买入金额，元")
    fee: Decimal = Field(description="已确定的批次买入费用，元")


class Allocation(Form):
    """
    从最新可归属资产分配至指定单元；不使用快照覆盖单元余额。
    """

    unit_id: str = Field(description="目标单元")
    account_snapshot_id: str = Field(description="用于预览的账户证据")
    cash: Decimal = Field(ge=0, description="拟分配现金，元")
    lots: tuple[AllocateLot, ...] = Field(description="拟归属的已有持仓批次")


class AllocationView(Form):
    """
    预览身份只允许确认一次；确认须重验账户事实和预占。
    """

    allocation_id: str = Field(description="归属预览和确认的稳定身份")
    allocation: Allocation = Field(description="固定预览内容")
    snapshot_received_at: datetime = Field(description="预览使用的已保存账户快照时间")
    status: Literal["preview", "confirmed"] = Field(description="预览或已确认")


class Unassigned(Form):
    """
    尚未归属的资产及外部账户差异。
    """

    account_snapshot_id: str = Field(description="账户证据身份")
    snapshot_received_at: datetime = Field(description="所用已保存账户快照的采集时间")
    cash: Decimal | None = Field(description="未分配现金，元；现金证据不可用时为空")
    holdings: tuple[AccountHolding, ...] = Field(description="未分配持仓，股")
    differences: tuple[str, ...] = Field(description="待核对差异，受影响交易不得继续")


class ServiceStatus(Form):
    """
    分别显示各项能力和内置服务的最新证据。插件启动状态和外部读取状态分开显示。
    """

    service: Literal["sources", "market", "advice", "terminal", "calendar", "scheduler", "reconciliation"] = Field(
        description="能力或内置服务身份"
    )
    state: Literal["available", "limited", "failed", "unknown", "idle", "open", "closed"] = Field(
        description="外部可用性、空闲状态或日历判定"
    )
    checked_at: datetime | None = Field(description="最近检查时间；未检查为空")
    reason: str | None = Field(description="脱敏后的状态说明")
    plugin_state: Literal["unselected", "unavailable", "partial", "available"] | None = Field(
        default=None,
        description="能力对应的插件加载与启动汇总状态；内置服务或尚未插件化的能力为空",
    )
    terminal_session: TerminalSessionStatus | None = Field(
        default=None,
        description="终端接入能力的登录、身份核验与完整核对细分状态；非终端能力或内置服务为空",
    )


class Ledger(Protocol):
    """
    工作流读取持仓，执行域规划时读取最新资源、发送前重验并预占、确认成交后原子记账。
    只使用传入的事务和已采集的事实，不等待终端，不自行提交。
    """

    def units(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]: ...
    def positions(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Position, ...]: ...
    def day_start_positions(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None
    ) -> dict[PositionKey, int]: ...
    def reservations(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]: ...
    def context(
        self, tx: ReadTx, position: PositionKey, as_of: date, last: Decimal | None, *, need_held_days: bool = True
    ) -> PositionContext: ...
    def fee_rule(self, tx: ReadTx) -> FeeRule: ...
    def cumulative_fee(
        self, rule: FeeRule, side: Literal["buy", "sell"], amount: Decimal, security: Security
    ) -> Decimal: ...
    def reserve(self, tx: WriteTx, order_id: str, plan: Plan, account: AccountResources | None) -> Reservation: ...
    def check_reserved_submission(
        self, tx: ReadTx, order_id: str, plan: Plan, account: AccountResources
    ) -> AccountResources:
        """
        在同步原生发送前重验固定计划。调用方须先排除本原单占用再传入账户推算资源；
        当前原单预占不符或资源不足时拒绝许可。
        """
        ...

    def apply_fill(
        self, tx: WriteTx, plan: Plan, fill: Fill, previous_shares: int, previous_amount: Decimal
    ) -> Decimal | None: ...
    def release_remainder(self, tx: WriteTx, order_id: str) -> None: ...
    def set_daily_position_limit_in_tx(
        self, tx: WriteTx, unit_id: str, position_limit_pct: Decimal, *, effective_date: date
    ) -> Unit:
        raise Rejected(Problem("unsupported", "当前账本实现不支持单日总仓位上限设置"))

    def set_daily_position_limit(self, unit_id: str, position_limit_pct: Decimal, *, effective_date: date) -> Unit:
        raise Rejected(Problem("unsupported", "当前账本实现不支持单日总仓位上限设置"))

    def clear_daily_position_limit_in_tx(self, tx: WriteTx, unit_id: str) -> Unit:
        raise Rejected(Problem("unsupported", "当前账本实现不支持单日总仓位上限清除"))

    def clear_daily_position_limit(self, unit_id: str) -> Unit:
        raise Rejected(Problem("unsupported", "当前账本实现不支持单日总仓位上限清除"))

    def apply_position_limit_action_in_tx(
        self,
        tx: WriteTx,
        unit_id: str,
        *,
        target_pct: Decimal,
        duration: Literal["today", "persistent"],
        operation: Literal["set", "lower_only"],
        trading_date: date,
    ) -> tuple[Decimal, Decimal, bool]:
        raise Rejected(Problem("unsupported", "当前账本实现不支持总仓位上限风控动作"))


class PlanningStore(Protocol):
    """
    交易规划器所需的批次、计划、未决原单与规划裁决存储协议。
    """

    def save_batch(self, tx: WriteTx, batch: Batch) -> None: ...
    def get_batch(self, tx: ReadTx, batch_id: str) -> Batch: ...
    def save_plan(self, tx: WriteTx, plan: Plan) -> None: ...
    def get_plan(self, tx: ReadTx, plan_id: str) -> Plan: ...
    def list_plans(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        status: PlanStatus | None = None,
        unit_id: str | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]: ...
    def list_unsent_plans(self, tx: ReadTx) -> tuple[Plan, ...]: ...
    def list_unreconciled_orders(self, tx: ReadTx) -> tuple[Order, ...]: ...
    def find_order_by_plan(self, tx: ReadTx, plan_id: str) -> Order | None: ...
    def save_order(self, tx: WriteTx, order: Order) -> None: ...
    def insert_decisions(self, tx: WriteTx, batch_id: str, decisions: Sequence[PlanningDecision]) -> None: ...


class Execution(Protocol):
    """
    工作流将已收拢批次交交易执行域；暂停/关闭授权在工作流控制事务内按环境使未发计划失效，同时支持查询在途委托、成交事实及发起撤单。
    """

    def plan_batch(self, batch: Batch) -> tuple[Plan, ...]: ...
    def invalidate_unsent(
        self,
        tx: WriteTx,
        workflow_id: str,
        reason: str,
        *,
        run_ids: frozenset[str] | None = None,
        environment: TradingEnvironment | None = None,
    ) -> None: ...
    def open_orders_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]: ...
    def trade_fills_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_id: str,
        environment: TradingEnvironment | None = None,
        cycle_id: str | None = None,
    ) -> tuple[FillRecord, ...]: ...
    def cancel_order(self, order_id: str, key: str) -> Order: ...


class TradingTerminal(Protocol):
    """
    注入的终端边界；调用有期限，结果未知时仅核对。下单内部只在发送许可事务中同步提交原生命令。
    """

    def send(self, order_id: str, plan: Plan, deadline: datetime) -> TerminalOrderEvidence: ...
    def query(self, order: Order, deadline: datetime) -> TerminalOrderEvidence: ...
    def cancel(self, order: Order, deadline: datetime) -> TerminalOrderEvidence: ...


__all__ = [
    "BOOK_PRICING_MODES",
    "BUY_SIZING_MODES",
    "CASH_DIFFERENCES",
    "DEFAULT_SIMULATION_FEE",
    "REBALANCE_SIZING_MODES",
    "SELL_SIZING_MODES",
    "AccountBaseline",
    "AccountFreeze",
    "AccountHolding",
    "AccountReconciliation",
    "AccountRefreshNeeded",
    "AccountResourceIssue",
    "AccountResources",
    "AccountSnapshot",
    "ActiveCycleBaseline",
    "AllocateLot",
    "Allocation",
    "AllocationView",
    "BacktestFineFallback",
    "BacktestMatchingConfig",
    "BacktestMatchingMode",
    "BacktestSlippageMode",
    "Batch",
    "BookedFill",
    "BoundOrigin",
    "BuySizingMode",
    "CancelState",
    "CashAdjustment",
    "CashSync",
    "DifferenceCode",
    "DividendSettlement",
    "DryRunPreviewSkip",
    "Execution",
    "ExecutionFunnelRaw",
    "ExecutionStats",
    "ExternalAllocation",
    "ExternalFill",
    "ExternalOrderRef",
    "ExternalTrade",
    "FeeRule",
    "FeeStats",
    "Fill",
    "FillRecord",
    "Form",
    "FunnelPlanRow",
    "Intent",
    "Ledger",
    "LedgerPosting",
    "Lot",
    "LotConsumption",
    "MinDeltaUnit",
    "OpenOrderSnapshot",
    "Order",
    "OrderActions",
    "OrderEventFacts",
    "OrderEventKind",
    "OrderFillNotification",
    "OrderLifecycleNotification",
    "OrderOrigin",
    "OrderReconciliation",
    "OrderScope",
    "OrderSummary",
    "OrderTerminalNotification",
    "OrderTermination",
    "OverviewAttributionDimension",
    "OverviewAttributionRow",
    "OverviewBucketStat",
    "OverviewBuyPerformance",
    "OverviewClosedTrade",
    "OverviewConfirmationStat",
    "OverviewDailyPnl",
    "OverviewDetailTotals",
    "OverviewDistributions",
    "OverviewExecutionFunnel",
    "OverviewFilterOption",
    "OverviewFilterOptions",
    "OverviewMonthlyPnl",
    "OverviewOpenPosition",
    "OverviewPerformanceSummary",
    "OverviewRange",
    "OverviewSkipReasonStat",
    "PendingResourceRejection",
    "Plan",
    "PlanCancellationConflict",
    "PlanResources",
    "PlanStatus",
    "PlanningDecision",
    "PlanningSkip",
    "PlanningStore",
    "Position",
    "Pricing",
    "PricingMode",
    "PricingOffsetMode",
    "PricingSourceKind",
    "ProjectedAccountHolding",
    "RebalanceDirection",
    "RebalanceSizingMode",
    "ReconciliationCheck",
    "ReconciliationChecks",
    "Reservation",
    "ResourceRejectionState",
    "RunTradeEvidence",
    "SellSizingMode",
    "SendState",
    "ServiceStatus",
    "ShortagePolicy",
    "SimBookSide",
    "SimulatedMatch",
    "SimulatedMatchLevel",
    "SimulationCycle",
    "SimulationTrade",
    "SubmissionGate",
    "SubmissionPermissions",
    "TerminalCheckView",
    "TerminalOrderEvidence",
    "TerminalSessionStatus",
    "TradeAction",
    "TradeRule",
    "TradeSizing",
    "TradeSizingMode",
    "TradeStats",
    "TradeUnitScope",
    "TradingEnvironment",
    "TradingTerminal",
    "Unassigned",
    "Unit",
    "UnitBlocker",
    "UnitConfig",
    "compute_open_budget",
    "default_pricing_for_mode",
    "default_trade_pricing",
    "default_trade_sizing",
    "difference_blocker",
    "is_direct_plan_time_price_spec",
    "lot_is_sellable",
    "resolve_manual_limit_trading_date",
    "submission_blockers",
]
