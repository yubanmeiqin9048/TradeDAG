"""
P05 资产归属与账本合同。账户快照是外部证据而非单元余额；跨职责方法加入调用方事务。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, with_config

from .common import PositionKey, Problem, Rejected, Security, Side
from .formulas import PositionContext
from .runtime import ReadTx, WriteTx

if TYPE_CHECKING:
    from .execution import Fill, Plan


class AccountRefreshNeeded(Rejected):
    """
    当前账户存在可重试的读取阻断，可在固定计划原期限内触发一次完整核对。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(Problem("read_failed", reason))


type DifferenceCode = Literal["cash_unavailable", "cash_deficit", "holding_shortfall"]
type TradingEnvironment = Literal["live", "simulated"]
type TradingMode = Literal["allow_all", "reduce_only", "paused"]
type RiskConstraintValidity = Literal["trading_day", "permanent"]

MISSING_VALUATION = "持仓缺少有效估值，无法确定单元总资产"
_ZERO = Decimal(0)
_ONE = Decimal(1)
_CENT = Decimal("0.01")
_RATIO_QUANT = Decimal("0.000001")

TRADING_MODE_STRICTNESS: dict[TradingMode, int] = {
    "allow_all": 0,
    "reduce_only": 1,
    "paused": 2,
}


def strictest_trading_mode(modes: Iterable[TradingMode]) -> TradingMode:
    """
    按严格度（暂停委托 > 只减不增 > 允许买卖）返回最严格的交易模式。
    """
    return max(modes, key=TRADING_MODE_STRICTNESS.__getitem__)


# 现金类差异只限制买入；卖出的证据依赖见 ADR-0010。
CASH_DIFFERENCES: frozenset[DifferenceCode] = frozenset(("cash_unavailable", "cash_deficit"))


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
class UnitConfig:
    """
    交易单元永久风控配置：持股名额按不同证券计；可选单股最大仓位上限仅约束主动增持；
    最大总仓位为永久硬顶（默认 100%），日初默认状态用于跨交易日回落。
    """

    name: str
    max_holdings: int
    max_single_position_pct: Annotated[
        Decimal | None,
        Field(description="可选单股最大仓位比例（0 < pct <= 1，例如 0.30 表示 30%）；为空表示不限"),
    ] = None
    max_total_position_pct: Annotated[
        Decimal,
        Field(description="永久总仓位硬顶（0 < pct <= 1，例如 0.80 表示 80%）；默认 1.0 表示 100%"),
    ] = Decimal(1)
    default_trading_mode: Annotated[
        TradingMode,
        Field(description="跨日自动回落或无有效约束/覆写时的日初默认交易模式"),
    ] = "allow_all"
    default_total_position_pct: Annotated[
        Decimal | None,
        Field(description="日初默认总仓位上限（0 < pct <= 最大总仓位）；为空表示沿用最大总仓位"),
    ] = None


@dataclass(frozen=True)
class UnitManualRiskOverride:
    """
    盘中人工风控覆写当日有效；模拟重置产生的暂停锁定持续至用户主动恢复。
    """

    trading_mode: Annotated[TradingMode | None, Field(description="人工设定的交易模式；为空表示沿用日初默认交易模式")]
    total_position_pct: Annotated[
        Decimal | None,
        Field(description="人工设定的总仓位上限（0 < pct <= 1，合成时受最大总仓位封顶）；为空表示沿用日初默认上限"),
    ]
    trading_date: Annotated[date, Field(description="该人工覆写所属的北京时间交易日")]
    locked_today: Annotated[bool, Field(description="是否锁定至当日收盘；锁定时屏蔽自动控仓写入")]
    updated_at: Annotated[datetime, Field(description="最近一次人工修改时间")]
    note: Annotated[str, Field(description="人工修改备注说明")] = ""
    until_cleared: Annotated[bool, Field(description="是否持续锁定至人工解除或重新设定")] = field(default_factory=bool)


@dataclass(frozen=True)
class UnitRiskConstraint:
    """
    由某个工作流触发入口写入交易单元的风控约束；同一入口按轮次替换，不同入口取最严合成。
    """

    unit_id: Annotated[str, Field(description="受约束的交易单元身份")]
    workflow_id: Annotated[str, Field(description="来源工作流身份")]
    entry_id: Annotated[str, Field(description="来源触发入口身份")]
    trading_mode: Annotated[TradingMode, Field(description="本入口要求的交易模式")]
    total_position_pct: Annotated[
        Decimal | None,
        Field(description="本入口要求的总仓位上限（0 < pct <= 1）；为空表示不额外收紧仓位上限"),
    ]
    validity: Annotated[RiskConstraintValidity, Field(description="有效期：trading_day 仅当日有效，permanent 持续有效")]
    trading_date: Annotated[date, Field(description="写入时所属的北京时间交易日")]
    run_id: Annotated[str | None, Field(description="产生本次约束的工作流轮次身份")]
    updated_at: Annotated[datetime, Field(description="约束更新时间")]
    label: Annotated[str, Field(description="面向用户的来源说明或标签")] = ""
    permanent_mode: Annotated[TradingMode | None, Field(description="混合有效期约束次日起保留的模式")] = None
    permanent_cap: Annotated[Decimal | None, Field(description="混合有效期约束次日起保留的上限")] = None
    permanent_label: Annotated[str, Field(description="混合有效期约束次日起保留的标签")] = field(default_factory=str)


@dataclass(frozen=True)
class UnitRiskChange:
    """
    交易单元最终生效风控状态变更事实，供事务内监听方消费。
    """

    unit_id: str
    previous_mode: TradingMode
    new_mode: TradingMode
    previous_cap: Decimal
    new_cap: Decimal
    active_constraints: tuple[UnitRiskConstraint, ...]
    workflow_id: str | None = None
    entry_id: str | None = None
    run_id: str | None = None


def merge_unit_risk_constraints(constraints: Sequence[UnitRiskConstraint]) -> UnitRiskConstraint:
    """
    将同一触发入口（unit_id, workflow_id, entry_id）在单轮并行激活的多条控仓约束取严合并为一条。
    模式取最严，总仓位上限取非空最小值；混合有效期时另存次日起仍有效的合成结果。
    """
    if not constraints:
        raise ValueError("待合并的风控约束不能为空")
    first = constraints[0]
    mode = strictest_trading_mode(c.trading_mode for c in constraints)
    caps = [c.total_position_pct for c in constraints if c.total_position_pct is not None]
    cap = min(caps) if caps else None
    permanent = [c for c in constraints if c.validity == "permanent"]
    remaining = merge_unit_risk_constraints(permanent) if 0 < len(permanent) < len(constraints) else None
    labels = tuple(dict.fromkeys(c.label.strip() for c in constraints if c.label.strip()))
    return UnitRiskConstraint(
        unit_id=first.unit_id,
        workflow_id=first.workflow_id,
        entry_id=first.entry_id,
        trading_mode=mode,
        total_position_pct=cap,
        validity="permanent" if permanent else "trading_day",
        trading_date=first.trading_date,
        run_id=first.run_id,
        updated_at=max(c.updated_at for c in constraints),
        label="；".join(labels),
        permanent_mode=remaining.trading_mode if remaining else None,
        permanent_cap=remaining.total_position_pct if remaining else None,
        permanent_label=remaining.label if remaining else "",
    )


@dataclass(frozen=True)
class UnitRiskMetrics:
    """
    交易单元实时估值与风控指标快照；金额单位为元，比例为 0..1 小数。
    生效总仓位上限为 100% 时，可增持预算恒等于单元可用资金（cash - reserved_cash），不依赖持仓估值。
    """

    market_value: Annotated[Decimal | None, Field(description="当前持仓市值（元）；任一持仓缺有效估值时为空")]
    total_assets: Annotated[Decimal | None, Field(description="单元总资产（现金 + 持仓市值，元）；缺有效估值时为空")]
    current_position_pct: Annotated[
        Decimal | None,
        Field(description="当前总仓位（持仓市值 / 单元总资产）；缺有效估值或总资产为 0 时为空"),
    ]
    position_with_open_orders_pct: Annotated[
        Decimal | None,
        Field(description="含在途总仓位（(持仓市值 + 买入资金预占) / 单元总资产）；缺有效估值或总资产为 0 时为空"),
    ]
    incrementable_budget: Annotated[
        Decimal | None,
        Field(description="可增持预算（元）；上限为 100% 时恒等于可用资金，低于 100% 且缺估值时为空"),
    ]
    overweight_pct: Annotated[
        Decimal | None,
        Field(description="超仓比例（max(0, 当前总仓位 - 生效总仓位上限)）；当前总仓位不可计算时为空"),
    ]
    valuation_reason: Annotated[str | None, Field(description="持仓估值缺失原因；估值完整时为空")] = None


def synthesize_unit_risk(
    config: UnitConfig,
    override: UnitManualRiskOverride | None,
    constraints: tuple[UnitRiskConstraint, ...],
    today: date,
) -> tuple[TradingMode, Decimal, UnitManualRiskOverride | None, tuple[UnitRiskConstraint, ...]]:
    """
    按当前北京时间交易日合成交易单元最终生效的交易模式、总仓位上限，以及仍有效的覆写与约束集合。
    """
    hard_cap = config.max_total_position_pct
    default_cap = (
        hard_cap if config.default_total_position_pct is None else min(hard_cap, config.default_total_position_pct)
    )
    active_constraints = tuple(
        replace(
            constraint,
            trading_mode=constraint.permanent_mode,
            total_position_pct=constraint.permanent_cap,
            label=constraint.permanent_label,
            permanent_mode=None,
            permanent_cap=None,
            permanent_label="",
        )
        if constraint.trading_date != today and constraint.permanent_mode is not None
        else constraint
        for constraint in constraints
        if constraint.validity == "permanent" or constraint.trading_date == today
    )
    active_override = override if override and (override.until_cleared or override.trading_date == today) else None

    if active_constraints and not (active_override and active_override.locked_today):
        mode = strictest_trading_mode(c.trading_mode for c in active_constraints)
        explicit_caps = [c.total_position_pct for c in active_constraints if c.total_position_pct is not None]
        cap = min(hard_cap, *explicit_caps) if explicit_caps else default_cap
        return mode, cap, active_override, active_constraints

    if active_override is not None:
        mode = active_override.trading_mode or config.default_trading_mode
        raw_cap = active_override.total_position_pct if active_override.total_position_pct is not None else default_cap
        return mode, min(hard_cap, raw_cap), active_override, active_constraints

    return config.default_trading_mode, default_cap, None, ()


def compute_unit_risk_metrics(
    unit: Unit,
    positions: Sequence[Position],
    prices: Mapping[Security, Decimal],
    *,
    fallback_reason: str | None = None,
) -> UnitRiskMetrics:
    """
    依据交易单元账本现金、预占、持仓与尽力获取的最新价计算估值与风控指标。
    生效总仓位上限为 100% 时，可增持预算恒等于可用资金，不依赖持仓估值。
    """
    available_cash = max(_ZERO, unit.cash - unit.reserved_cash)
    effective_cap = unit.effective_total_position_pct
    active_positions = [p for p in positions if p.shares > 0]
    if not active_positions:
        total_assets = unit.cash
        if total_assets > _ZERO:
            current_pct: Decimal | None = _ZERO
            with_open_pct: Decimal | None = (unit.reserved_cash / total_assets).quantize(
                _RATIO_QUANT, rounding=ROUND_HALF_UP
            )
            overweight: Decimal | None = _ZERO
        else:
            current_pct = with_open_pct = overweight = None
        budget = (
            available_cash
            if effective_cap == _ONE
            else max(_ZERO, min(available_cash, total_assets * effective_cap - unit.reserved_cash)).quantize(
                _CENT, rounding=ROUND_DOWN
            )
        )
        return UnitRiskMetrics(
            market_value=_ZERO,
            total_assets=total_assets,
            current_position_pct=current_pct,
            position_with_open_orders_pct=with_open_pct,
            incrementable_budget=budget,
            overweight_pct=overweight,
            valuation_reason=None,
        )

    missing = [
        p.position.security
        for p in active_positions
        if (price := prices.get(p.position.security)) is None or not price.is_finite() or price <= _ZERO
    ]
    if missing:
        reason = fallback_reason or "缺少持仓估值：" + "、".join(f"{s.market}{s.code}" for s in missing)
        return UnitRiskMetrics(
            market_value=None,
            total_assets=None,
            current_position_pct=None,
            position_with_open_orders_pct=None,
            incrementable_budget=available_cash if effective_cap == _ONE else None,
            overweight_pct=None,
            valuation_reason=reason,
        )

    market_value = sum((Decimal(p.shares) * prices[p.position.security] for p in active_positions), _ZERO).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    total_assets = unit.cash + market_value
    if total_assets > _ZERO:
        current_pct = (market_value / total_assets).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)
        with_open_pct = ((market_value + unit.reserved_cash) / total_assets).quantize(
            _RATIO_QUANT, rounding=ROUND_HALF_UP
        )
        overweight = max(_ZERO, current_pct - effective_cap)
    else:
        current_pct = with_open_pct = overweight = None
    budget = (
        available_cash
        if effective_cap == _ONE
        else max(_ZERO, min(available_cash, total_assets * effective_cap - market_value - unit.reserved_cash)).quantize(
            _CENT, rounding=ROUND_DOWN
        )
    )
    return UnitRiskMetrics(
        market_value=market_value,
        total_assets=total_assets,
        current_position_pct=current_pct,
        position_with_open_orders_pct=with_open_pct,
        incrementable_budget=budget,
        overweight_pct=overweight,
        valuation_reason=None,
    )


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
    effective_trading_mode: Annotated[TradingMode, Field(description="合成后的当前生效交易模式")] = "allow_all"
    effective_total_position_pct: Annotated[
        Decimal, Field(description="合成后的当前生效总仓位上限（0 < pct <= 1）")
    ] = Decimal(1)
    manual_override: Annotated[
        UnitManualRiskOverride | None,
        Field(description="当日有效的人工风控覆写；跨交易日或未设置时为空"),
    ] = None
    risk_constraints: Annotated[
        tuple[UnitRiskConstraint, ...],
        Field(description="当前生效的各触发入口风控约束列表"),
    ] = ()
    risk_metrics: Annotated[
        UnitRiskMetrics | None,
        Field(description="基于尽力实时报价估算的仓位与可增持预算指标；未做估值计算时为空"),
    ] = None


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


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FeeRule:
    """
    A 股交易费用按同一原单的累计成交金额计算，各项分别四舍五入到分。
    写入时由字段约束拒绝负数和非有限值，计算时不再重验。
    """

    commission_rate: Annotated[Decimal, Field(ge=0, description="买卖双向的佣金费率，按成交金额的比例填写，非负")]
    minimum_commission: Annotated[Decimal, Field(ge=0, description="每笔委托的最低佣金，单位元，非负")]
    transfer_fee_rate: Annotated[Decimal, Field(ge=0, description="买卖双向的过户费率，按成交金额的比例填写，非负")]
    stamp_tax_rate: Annotated[
        Decimal, Field(ge=0, description="仅卖出收取的证券交易印花税率，按成交金额的比例填写，非负")
    ]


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
class ExternalOrderRef:
    """
    外部原单精确身份：绑定账户、原委托日与保留原文及前导零的合同号。
    """

    account_id: str
    order_date: date
    contract_number: str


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


class Ledger(Protocol):
    """
    P04 读取持仓，P06 规划时读取最新资源、发送前重验并预占、确认成交后原子记账。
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
    def cumulative_fee(self, rule: FeeRule, side: Literal["buy", "sell"], amount: Decimal) -> Decimal: ...
    def reserve(
        self,
        tx: WriteTx,
        order_id: str,
        plan: Plan,
        account: AccountResources | None,
        *,
        valuation_prices: Mapping[Security, Decimal] | None = None,
    ) -> Reservation:
        """
        在调用方写事务内重验资产约束并按原单身份预占，不自行提交。

        :param valuation_prices: 持仓估值价格映射（单位元）；生效总仓位上限低于 100% 且买入时用于核验可增持预算，缺价则拒绝预占。
        """
        ...

    def check_reserved_submission(
        self,
        tx: ReadTx,
        order_id: str,
        plan: Plan,
        account: AccountResources,
        *,
        valuation_prices: Mapping[Security, Decimal] | None = None,
    ) -> AccountResources:
        """
        在同步原生发送前重验固定计划。调用方须先排除本原单占用再传入账户推算资源；
        当前原单预占不符或资源不足时拒绝许可。
        """
        ...

    def apply_fill(
        self, tx: WriteTx, plan: Plan, fill: Fill, previous_shares: int, previous_amount: Decimal
    ) -> None: ...
    def release_remainder(self, tx: WriteTx, order_id: str) -> None: ...


class UnitRiskLedger(Ledger, Protocol):
    """
    扩展单元风控约束写入、回收监听、提交后事件派发与盈亏估值查询的账本协议。
    """

    def add_unit_risk_listener(
        self,
        listener: Callable[[WriteTx, UnitRiskChange], None],
        *,
        on_committed: Callable[[UnitRiskChange], None] | None = None,
    ) -> None: ...

    def rollover_unit_risk_in_tx(self, tx: WriteTx, today: date) -> list[UnitRiskChange]: ...

    def apply_entry_unit_risk_constraints_in_tx(
        self,
        tx: WriteTx,
        *,
        workflow_id: str,
        entry_id: str,
        run_id: str,
        constraints: Mapping[str, UnitRiskConstraint],
        out_changes: list[UnitRiskChange] | None = None,
    ) -> dict[str, tuple[Unit, Unit]]: ...

    def reconcile_workflow_risk_constraints_in_tx(
        self,
        tx: WriteTx,
        workflow_id: str,
        keep_pairs: frozenset[tuple[str, str]],
        *,
        out_changes: list[UnitRiskChange] | None = None,
    ) -> int: ...

    def emit_unit_risk_changes(self, changes: Sequence[UnitRiskChange]) -> None: ...

    def unit_valuation_securities_in_tx(
        self, tx: ReadTx, unit: Unit, today: date, *, include_today_postings: bool
    ) -> tuple[Security, ...]: ...

    def unit_pnl_and_drawdown_in_tx(
        self,
        tx: ReadTx,
        unit: Unit,
        *,
        prices: Mapping[Security, Decimal],
        previous_closes: Mapping[Security, Decimal],
        today: date,
        need_today_pnl: bool,
        need_drawdown: bool,
    ) -> tuple[Decimal | None, Decimal | None, str | None]: ...
