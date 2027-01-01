"""
纯内存资产账本状态机与通用核算规则；零 SQL、零事务依赖，供实盘事务投影、历史回测沙箱与纯单元测试共用。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import uuid4

from tradedag_sdk import BEIJING, Clock, CorporateAction, Problem, Rejected, Security, is_etf_security
from tradedag_sdk.types import PositionKey, Side

from tradedag.formula.models import PositionContext
from tradedag.kernel.rules import CENT, ZERO, cumulative_fee, proportional_lot_cost
from tradedag.trading.models import (
    DEFAULT_SIMULATION_FEE,
    AccountResources,
    Allocation,
    CashAdjustment,
    DividendSettlement,
    FeeRule,
    Fill,
    Lot,
    LotConsumption,
    Plan,
    Position,
    Reservation,
    SimulationCycle,
    SimulationTrade,
    TradingEnvironment,
    Unassigned,
    Unit,
    UnitBlocker,
    UnitConfig,
    submission_blockers,
)

_TEN = Decimal(10)


@dataclass(frozen=True)
class FillSettlement:
    """
    单笔成交核算产生的纯状态变更指令，供内存账本直接应用或事务服务原子落盘。
    """

    unit_id: str
    unit_cash: Decimal
    fee: Decimal
    cost_removed: Decimal
    new_lot: Lot | None
    lot_consumptions: tuple[LotConsumption, ...]
    reserved_cash: Decimal
    reserved_shares: int
    reservation_status: Literal["active", "consumed"]


def validate_unit_config(config: UnitConfig) -> None:
    """
    校验交易单元名称、持股名额、单股最大仓位上限与持久基准总仓位上限约束。
    """
    if not config.name.strip() or config.max_holdings < 1:
        raise Rejected(Problem("invalid", "单元名称或持股名额无效"))
    pct = config.max_single_position_pct
    if pct is not None and (not pct.is_finite() or pct <= ZERO or pct > Decimal(1)):
        raise Rejected(Problem("invalid", "单股最大仓位上限须在 0 到 100% 之间（不含 0%）"))
    base_pct = config.base_position_limit_pct
    if not base_pct.is_finite() or base_pct < ZERO or base_pct > Decimal(1):
        raise Rejected(Problem("invalid", "单元基准总仓位上限须在 0% 到 100% 之间"))


def _validate_position_limit_pct(pct: Decimal) -> None:
    if not pct.is_finite() or pct < ZERO or pct > Decimal(1):
        raise Rejected(Problem("invalid", "单元总仓位上限须在 0% 到 100% 之间"))


def compute_positions(
    lots: Sequence[Lot],
    reservations: Sequence[Reservation],
    as_of: date,
) -> tuple[Position, ...]:
    """
    按交易单元与证券归并剩余批次与活动卖出预占，计算汇总持仓、可卖股数与含费加权成本价。
    """
    groups: dict[PositionKey, list[Lot]] = defaultdict(list)
    for lot in lots:
        if lot.remaining_shares > 0:
            groups[lot.position].append(lot)
    reserved: dict[PositionKey, int] = defaultdict(int)
    for item in reservations:
        if item.status == "active":
            reserved[item.position] += item.shares
    result: list[Position] = []
    for position, pos_lots in groups.items():
        shares = sum(lot.remaining_shares for lot in pos_lots)
        sellable = sum(lot.remaining_shares for lot in pos_lots if lot.is_sellable_on(as_of))
        cost = sum((lot.remaining_amount + lot.remaining_fee for lot in pos_lots), ZERO) / shares
        latest = next((lot.position for lot in reversed(pos_lots) if lot.position.security.name), position)
        result.append(Position(latest, shares, max(0, sellable - reserved[position]), reserved[position], cost))
    return tuple(result)


def plan_lot_consumptions(
    lots: Sequence[Lot],
    position: PositionKey,
    shares: int,
    sold_on: date,
    *,
    allow_same_day_etf: bool = False,
) -> tuple[Decimal, tuple[LotConsumption, ...]]:
    """
    按 FIFO 顺序从指定持仓的当日可卖批次中扣减卖出股数，返回移出的含费总成本与各批次剩余状态更新项。
    """
    eligible = [
        lot
        for lot in lots
        if lot.remaining_shares > 0
        and lot.position == position
        and lot.is_sellable_on(sold_on, allow_same_day_etf=allow_same_day_etf)
    ]
    if sum(lot.remaining_shares for lot in eligible) < shares:
        raise Rejected(Problem("insufficient_evidence", "成交日原单元没有足够可卖批次"))
    removed = ZERO
    needed = shares
    updates: list[LotConsumption] = []
    for lot in eligible:
        take = min(needed, lot.remaining_shares)
        if not take:
            break
        left = lot.remaining_shares - take
        amount = proportional_lot_cost(lot.remaining_amount, take, lot.remaining_shares, left)
        fee = proportional_lot_cost(lot.remaining_fee, take, lot.remaining_shares, left)
        updates.append(
            LotConsumption(
                lot_id=lot.lot_id,
                remaining_shares=left,
                remaining_amount=lot.remaining_amount - amount,
                remaining_fee=lot.remaining_fee - fee,
                source_fill_id=lot.fill_id,
                buy_date=lot.trading_date,
                shares_removed=take,
                cost_removed=amount + fee,
            )
        )
        needed -= take
        removed += amount + fee
    return removed, tuple(updates)


def compute_fill_settlement(
    *,
    plan: Plan,
    fill: Fill,
    previous_shares: int,
    previous_amount: Decimal,
    unit_cash: Decimal,
    unit_lots: Sequence[Lot],
    allow_same_day_etf: bool = False,
    buy_same_day_sellable: bool | None = None,
) -> FillSettlement:
    """
    依据原单锁定费用规则计算单笔成交的累计差额费用、现金变化、新批次或 FIFO 消耗及剩余预占。
    """
    pos = plan.position
    remaining = plan.shares - previous_shares - fill.shares
    total = previous_amount + fill.amount
    total_fee = cumulative_fee(plan.fee_rule, plan.side, total, pos.security)
    fee = total_fee - cumulative_fee(plan.fee_rule, plan.side, previous_amount, pos.security)
    cash = unit_cash
    removed = ZERO
    reserved_cash = ZERO
    reserved_shares = 0
    new_lot: Lot | None = None
    lot_consumptions: tuple[LotConsumption, ...] = ()
    if plan.side == "buy":
        cash -= fill.amount + fee
        same_day = (
            buy_same_day_sellable
            if buy_same_day_sellable is not None
            else (is_etf_security(pos.security) and plan.same_day_sellable)
        )
        new_lot = Lot(
            uuid4().hex,
            pos,
            fill.trading_date,
            fill.shares,
            fill.amount,
            fee,
            fill.fill_id,
            same_day_sellable=same_day,
        )
        if remaining > 0:
            rest = plan.limit_price * remaining
            reserved_cash = rest + cumulative_fee(plan.fee_rule, "buy", total + rest, pos.security) - total_fee
    else:
        removed, lot_consumptions = plan_lot_consumptions(
            unit_lots,
            pos,
            fill.shares,
            fill.trading_date,
            allow_same_day_etf=allow_same_day_etf,
        )
        cash += fill.amount - fee
        reserved_shares = remaining
    return FillSettlement(
        unit_id=pos.unit_id,
        unit_cash=cash,
        fee=fee,
        cost_removed=removed,
        new_lot=new_lot,
        lot_consumptions=lot_consumptions,
        reserved_cash=reserved_cash,
        reserved_shares=reserved_shares,
        reservation_status="active" if remaining > 0 else "consumed",
    )


def check_submission_constraints(
    *,
    unit: Unit,
    plan: Plan,
    holding: Position | None,
    scoped_reservations: Sequence[Reservation],
    account: AccountResources | None,
    order_id: str | None = None,
) -> tuple[Decimal, int]:
    """
    校验固定计划提交前的环境、模拟周期、差异阻断、同股双向冲突、持股名额及资金/可卖量约束，返回所需预占的 (现金元, 股数)。
    """
    pos, side = plan.position, plan.side
    amount = plan.limit_price * plan.shares
    if (account is None) != (unit.environment == "simulated") or plan.cycle_id != unit.cycle_id:
        raise Rejected(Problem("blocked", "计划交易环境或模拟周期与单元不符"))
    if unit.submission_paused:
        raise Rejected(Problem("blocked", "模拟单元重置后尚未恢复提交"))
    blockers = submission_blockers(unit.blockers, side, pos.security)
    if unit.archived or blockers:
        raise Rejected(Problem("blocked", "单元已归档或存在待核对差异"))
    rs = [r for r in scoped_reservations if r.status == "active" and r.position.security == pos.security]
    own = next((r for r in rs if r.order_id == order_id), None)
    rs = [r for r in rs if r.order_id != order_id]
    if any((r.shares > 0) == (side == "buy") for r in rs):
        raise Rejected(
            Problem(
                "blocked",
                "同一账户同股存在反向原单占用" if account is not None else "本模拟单元同股存在反向原单占用",
            )
        )
    if any(r.position == pos for r in rs):
        raise Rejected(Problem("blocked", "本单元同股已有在途委托占用"))
    cash, shares = ZERO, 0
    if side == "buy":
        if not holding:
            quota = unit.occupied_holding_quota - bool(own and own.cash)
            if quota >= unit.config.max_holdings:
                raise Rejected(Problem("blocked", "超过单元持股名额"))
        cash = amount + plan.estimated_fee
        available_cash = account.available_cash if account is not None else unit.cash
        if available_cash is None:
            raise Rejected(Problem("read_failed", "买入等待有效现金证据"))
        if min(unit.cash - unit.reserved_cash + (own.cash if own else ZERO), available_cash) < cash:
            raise Rejected(Problem("insufficient_assets", "单元或账户可用现金不足"))
    else:
        shares = plan.shares
        available_shares = (
            shares
            if account is None
            else next((h.sellable_shares for h in account.holdings if h.security == pos.security), 0)
        )
        if available_shares is None:
            raise Rejected(Problem("read_failed", "卖出等待有效证券证据"))
        if not holding or min(holding.sellable_shares + (own.shares if own else 0), available_shares) < shares:
            raise Rejected(Problem("insufficient_assets", "原单元或账户可卖量不足"))
    return cash, shares


def build_allocated_lots(unit_id: str, assets: Unassigned, request: Allocation) -> tuple[Lot, ...]:
    """
    依据未分配持仓的可卖量将归属请求拆分为单元批次，正确标记当日场内 ETF 的可卖属性。
    """
    basis_day = assets.snapshot_received_at.astimezone(BEIJING).date()
    holdings = {h.security: h for h in assets.holdings}
    after_basis: Counter[Security] = Counter()
    for lot in request.lots:
        if lot.bought > basis_day:
            after_basis[lot.security] += lot.shares
    rem_unsellable = {sec: h.shares - h.sellable_shares - after_basis[sec] for sec, h in holdings.items()}
    built: list[Lot] = []
    for lot in request.lots:
        pos = PositionKey(unit_id, lot.security)
        if is_etf_security(lot.security) and lot.bought == basis_day:
            take_unsellable = min(lot.shares, max(0, rem_unsellable.get(lot.security, 0)))
            take_sellable = lot.shares - take_unsellable
            if take_unsellable:
                rem_unsellable[lot.security] -= take_unsellable
            if take_unsellable and take_sellable:
                unsellable_amount = proportional_lot_cost(lot.amount, take_unsellable, lot.shares, take_sellable)
                unsellable_fee = proportional_lot_cost(lot.fee, take_unsellable, lot.shares, take_sellable)
                built.append(
                    Lot(
                        uuid4().hex,
                        pos,
                        lot.bought,
                        take_unsellable,
                        unsellable_amount,
                        unsellable_fee,
                        None,
                        same_day_sellable=False,
                    )
                )
                built.append(
                    Lot(
                        uuid4().hex,
                        pos,
                        lot.bought,
                        take_sellable,
                        lot.amount - unsellable_amount,
                        lot.fee - unsellable_fee,
                        None,
                        same_day_sellable=True,
                    )
                )
            else:
                built.append(
                    Lot(
                        uuid4().hex,
                        pos,
                        lot.bought,
                        lot.shares,
                        lot.amount,
                        lot.fee,
                        None,
                        same_day_sellable=take_sellable > 0,
                    )
                )
        else:
            built.append(Lot(uuid4().hex, pos, lot.bought, lot.shares, lot.amount, lot.fee, None))
    return tuple(built)


def _aggregate_ex_date_actions(
    actions: Sequence[CorporateAction],
    trading_date: date,
) -> tuple[Decimal, Decimal, Decimal, Decimal] | None:
    cash_per_10 = ZERO
    bonus_per_10 = ZERO
    rights_per_10 = ZERO
    rights_price = ZERO
    for action in actions:
        if action.ex_date != trading_date:
            continue
        if action.cash_dividend_per_10 > ZERO:
            cash_per_10 += action.cash_dividend_per_10
        if action.bonus_shares_per_10 > ZERO:
            bonus_per_10 += action.bonus_shares_per_10
        if action.rights_shares_per_10 > ZERO and action.rights_price > ZERO:
            rights_per_10 += action.rights_shares_per_10
            rights_price = action.rights_price
    if cash_per_10 <= ZERO and bonus_per_10 <= ZERO and rights_per_10 <= ZERO:
        return None
    return cash_per_10, bonus_per_10, rights_per_10, rights_price


@dataclass
class _CycleRecord:
    cycle_id: str
    started_at: datetime
    initial_cash: Decimal
    paused: bool = False
    ended_at: datetime | None = None
    closing_cash: Decimal | None = None
    adjustments: list[CashAdjustment] = field(default_factory=list)
    trades: list[SimulationTrade] = field(default_factory=list)
    realized_pnl: Decimal = ZERO


@dataclass
class _UnitEntry:
    unit_id: str
    config: UnitConfig
    environment: TradingEnvironment
    cash: Decimal
    fee_rule: FeeRule | None
    archived: bool = False
    blockers: tuple[UnitBlocker, ...] = ()
    daily_position_limit_pct: Decimal | None = None
    daily_limit_date: date | None = None
    lots: list[Lot] = field(default_factory=list)
    reservations: dict[str, Reservation] = field(default_factory=dict)
    reservation_plans: dict[str, Plan] = field(default_factory=dict)
    cycles: list[_CycleRecord] = field(default_factory=list)
    day_start_shares: dict[tuple[str, date, str, str], int] = field(default_factory=dict)

    @property
    def active_cycle(self) -> _CycleRecord | None:
        if self.cycles and self.cycles[-1].ended_at is None:
            return self.cycles[-1]
        return None

    @property
    def cycle_id(self) -> str | None:
        cycle = self.active_cycle
        return cycle.cycle_id if cycle is not None else None

    @property
    def submission_paused(self) -> bool:
        cycle = self.active_cycle
        return cycle.paused if cycle is not None else False


class LedgerState:
    """
    纯内存统一交易账本状态机：管理实盘/虚拟/回测交易单元、现金流水、FIFO 持仓批次、T+1/ETF T+0 可卖规则、
    买卖预占、持股名额、累计费用成交记账、模拟周期重置及盘前除权除息结算，不依赖数据库或事务接口。
    """

    def __init__(
        self,
        clock: Clock,
        *,
        account_fee_rule: FeeRule | None = None,
        held_days_fn: Callable[[date, date], int] | None = None,
    ) -> None:
        self._clock = clock
        self._account_fee_rule = account_fee_rule
        self._held_days_fn = held_days_fn
        self._units: dict[str, _UnitEntry] = {}
        self._unit_order: list[str] = []

    @property
    def unit_order(self) -> tuple[str, ...]:
        """
        返回按创建顺序排列的全部单元标识。
        """
        return tuple(self._unit_order)

    def fee_rule(self) -> FeeRule:
        """
        读取账户级默认费用规则；尚未配置时抛出 missing_input 拒绝。
        """
        if self._account_fee_rule is None:
            raise Rejected(Problem("missing_input", "尚未配置账户费用规则"))
        return self._account_fee_rule

    def set_fee_rule(self, rule: FeeRule) -> FeeRule:
        """
        更新账户级费用规则。
        """
        self._account_fee_rule = rule
        return rule

    @staticmethod
    def cumulative_fee(rule: FeeRule, side: Side, amount: Decimal, security: Security) -> Decimal:
        """
        按股票与场内 ETF 规则计算原单累计成交费用。
        """
        return cumulative_fee(rule, side, amount, security)

    def add_unit(
        self,
        config: UnitConfig,
        *,
        unit_id: str | None = None,
        environment: TradingEnvironment = "simulated",
        initial_cash: Decimal | None = None,
        fee_rule: FeeRule | None = None,
        cycle_id: str | None = None,
        started_at: datetime | None = None,
    ) -> Unit:
        """
        新增交易单元；虚拟/回测单元自动开启首个活动模拟周期并初始化本金与费用规则。
        """
        validate_unit_config(config)
        uid = unit_id or uuid4().hex
        if uid in self._units:
            raise Rejected(Problem("invalid", f"交易单元标识已存在：{uid}"))
        if environment == "simulated":
            resolved_cash = initial_cash if initial_cash is not None else Decimal(1_000_000)
            resolved_fee = fee_rule or self._account_fee_rule or DEFAULT_SIMULATION_FEE
            cycle = _CycleRecord(
                cycle_id=cycle_id or uuid4().hex,
                started_at=started_at or self._clock.now(),
                initial_cash=resolved_cash,
            )
            entry = _UnitEntry(
                unit_id=uid,
                config=config,
                environment=environment,
                cash=resolved_cash,
                fee_rule=resolved_fee,
                cycles=[cycle],
            )
        else:
            if initial_cash is not None and initial_cash < ZERO:
                raise Rejected(Problem("invalid", "实盘单元初始现金不能为负"))
            if fee_rule is not None:
                raise Rejected(Problem("invalid", "实盘单元统一使用账户费用规则，不可指定独立费用规则"))
            entry = _UnitEntry(
                unit_id=uid,
                config=config,
                environment="live",
                cash=initial_cash if initial_cash is not None else ZERO,
                fee_rule=None,
            )
        self._units[uid] = entry
        self._unit_order.append(uid)
        return self._project_unit(entry)

    def _require_entry(self, unit_id: str) -> _UnitEntry:
        entry = self._units.get(unit_id)
        if entry is None:
            raise Rejected(Problem("not_found", "找不到交易单元"))
        return entry

    def _project_unit(self, entry: _UnitEntry) -> Unit:
        occupied: set[Security] = {lot.position.security for lot in entry.lots if lot.remaining_shares > 0}
        reserved_cash = ZERO
        for res in entry.reservations.values():
            if res.status == "active" and res.cash > ZERO:
                occupied.add(res.position.security)
                reserved_cash += res.cash
        today = self._clock.now().astimezone(BEIJING).date()
        if entry.daily_limit_date is not None and entry.daily_limit_date < today:
            daily_pct: Decimal | None = None
            daily_date: date | None = None
        else:
            daily_pct = entry.daily_position_limit_pct
            daily_date = entry.daily_limit_date
        return Unit(
            unit_id=entry.unit_id,
            config=entry.config,
            archived=entry.archived,
            cash=entry.cash,
            reserved_cash=reserved_cash,
            occupied_holding_quota=len(occupied),
            blockers=entry.blockers,
            environment=entry.environment,
            fee_rule=entry.fee_rule,
            cycle_id=entry.cycle_id,
            submission_paused=entry.submission_paused,
            daily_position_limit_pct=daily_pct,
            daily_limit_date=daily_date,
        )

    def get_unit(self, unit_id: str) -> Unit:
        """
        按标识读取单个交易单元的实时视图。
        """
        return self._project_unit(self._require_entry(unit_id))

    def units(
        self,
        unit_ids: tuple[str, ...] = (),
        *,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Unit, ...]:
        """
        按创建顺序返回符合筛选条件的交易单元视图。
        """
        id_set = set(unit_ids) if unit_ids else None
        out: list[Unit] = []
        for uid in self._unit_order:
            if id_set is not None and uid not in id_set:
                continue
            entry = self._units[uid]
            if environment is not None and entry.environment != environment:
                continue
            out.append(self._project_unit(entry))
        return tuple(out)

    def edit_unit(self, unit_id: str, config: UnitConfig) -> Unit:
        """
        修改单元配置；新持股名额上限不得小于当前已占用名额。
        """
        validate_unit_config(config)
        entry = self._require_entry(unit_id)
        projected = self._project_unit(entry)
        if projected.archived or config.max_holdings < projected.occupied_holding_quota:
            raise Rejected(Problem("blocked", "单元已归档或名额小于已有占用"))
        entry.config = config
        return self._project_unit(entry)

    def set_daily_position_limit(
        self,
        unit_id: str,
        position_limit_pct: Decimal,
        *,
        effective_date: date,
    ) -> Unit:
        """
        设置单元在指定北京交易日生效的单日临时总仓位比例上限。
        """
        _validate_position_limit_pct(position_limit_pct)
        entry = self._require_entry(unit_id)
        if entry.archived:
            raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限"))
        entry.daily_position_limit_pct = position_limit_pct
        entry.daily_limit_date = effective_date
        return self._project_unit(entry)

    def clear_daily_position_limit(self, unit_id: str) -> Unit:
        """
        清除单元的单交易日临时总仓位覆盖，恢复为持久基准总仓位上限。
        """
        entry = self._require_entry(unit_id)
        if entry.archived:
            raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限"))
        entry.daily_position_limit_pct = None
        entry.daily_limit_date = None
        return self._project_unit(entry)

    def apply_position_limit_action(
        self,
        unit_id: str,
        *,
        target_pct: Decimal,
        duration: Literal["today", "persistent"],
        operation: Literal["set", "lower_only"],
        trading_date: date,
    ) -> tuple[Decimal, Decimal, bool]:
        """
        按目标比例、生效范围与更新模式调整单元总仓位上限，返回 (原生效比例, 新生效比例, 是否产生变更)。
        """
        _validate_position_limit_pct(target_pct)
        entry = self._require_entry(unit_id)
        if entry.archived:
            raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限"))
        unit = self._project_unit(entry)
        prev = unit.effective_position_limit_pct(trading_date)
        has_daily_for_date = unit.daily_position_limit_pct is not None and unit.daily_limit_date == trading_date
        if duration == "today":
            new_daily = target_pct if operation == "set" else min(prev, target_pct)
            if operation == "lower_only" and new_daily >= prev and not has_daily_for_date:
                return prev, prev, False
            changed = unit.daily_position_limit_pct != new_daily or unit.daily_limit_date != trading_date
            if changed:
                entry.daily_position_limit_pct = new_daily
                entry.daily_limit_date = trading_date
            return prev, new_daily, changed
        old_base = unit.config.base_position_limit_pct
        if operation == "set":
            changed = (
                target_pct != old_base or unit.daily_position_limit_pct is not None or unit.daily_limit_date is not None
            )
            entry.config = replace(entry.config, base_position_limit_pct=target_pct)
            entry.daily_position_limit_pct = None
            entry.daily_limit_date = None
            return prev, target_pct, changed
        new_base = min(old_base, target_pct)
        base_changed = new_base != old_base
        if base_changed:
            entry.config = replace(entry.config, base_position_limit_pct=new_base)
        daily_changed = False
        if has_daily_for_date:
            assert unit.daily_position_limit_pct is not None
            new_daily = min(unit.daily_position_limit_pct, target_pct)
            daily_changed = new_daily != unit.daily_position_limit_pct
            if daily_changed:
                entry.daily_position_limit_pct = new_daily
                entry.daily_limit_date = trading_date
            new_effective = new_daily
        else:
            new_effective = new_base
        return prev, new_effective, base_changed or daily_changed

    def set_unit_fee(self, unit_id: str, rule: FeeRule) -> Unit:
        """
        修改虚拟单元独立费用规则。
        """
        entry = self._require_simulated(unit_id)
        entry.fee_rule = rule
        return self._project_unit(entry)

    def set_unit_blockers(self, unit_id: str, blockers: tuple[UnitBlocker, ...]) -> Unit:
        """
        替换指定单元的账户差异阻断列表。
        """
        entry = self._require_entry(unit_id)
        entry.blockers = blockers
        return self._project_unit(entry)

    def add_lot(self, lot: Lot) -> None:
        """
        向指定单元导入一条持仓批次（用于初始化期初持仓或测试）。
        """
        entry = self._require_entry(lot.position.unit_id)
        entry.lots.append(lot)

    def lots(self, unit_ids: tuple[str, ...] = ()) -> tuple[Lot, ...]:
        """
        按买入日及入账顺序返回仍有剩余份额的活动持仓批次。
        """
        target_ids = unit_ids if unit_ids else tuple(self._unit_order)
        indexed: list[tuple[date, int, Lot]] = []
        seq = 0
        for uid in target_ids:
            entry = self._units.get(uid)
            if entry is None:
                continue
            for lot in entry.lots:
                if lot.remaining_shares > 0:
                    indexed.append((lot.trading_date, seq, lot))
                seq += 1
        indexed.sort(key=lambda item: (item[0], item[1]))
        return tuple(item[2] for item in indexed)

    def reservations(self, unit_ids: tuple[str, ...] = ()) -> tuple[Reservation, ...]:
        """
        返回指定单元全部状态的原单预占。
        """
        target_ids = unit_ids if unit_ids else tuple(self._unit_order)
        out: list[Reservation] = []
        for uid in target_ids:
            entry = self._units.get(uid)
            if entry is not None:
                out.extend(entry.reservations.values())
        return tuple(out)

    def active_reservations(
        self,
        *,
        exclude_order_id: str | None = None,
        environment: TradingEnvironment | None = "live",
    ) -> tuple[Reservation, ...]:
        """
        返回处于 active 状态的在途预占；默认仅限实盘单元以匹配账户层推算口径。
        """
        out: list[Reservation] = []
        for uid in self._unit_order:
            entry = self._units[uid]
            if environment is not None and entry.environment != environment:
                continue
            out.extend(
                res
                for res in entry.reservations.values()
                if res.status == "active" and (exclude_order_id is None or res.order_id != exclude_order_id)
            )
        return tuple(out)

    def positions(self, unit_ids: tuple[str, ...] = (), *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        计算指定单元的当前持仓汇总；可卖量已扣除 T+1 未成熟批次与活动卖出预占。
        """
        today = as_of or self._clock.now().astimezone(BEIJING).date()
        return compute_positions(self.lots(unit_ids), self.reservations(unit_ids), today)

    def freeze_day_start_positions(self, trading_date: date) -> None:
        """
        在指定交易日盘前为全部单元冻结当前持仓股数作为日初基准。
        """
        for uid in self._unit_order:
            entry = self._units[uid]
            cycle_key = entry.cycle_id or ""
            by_sec: Counter[tuple[str, str]] = Counter()
            for lot in entry.lots:
                if lot.remaining_shares > 0:
                    by_sec[(lot.position.security.market, lot.position.security.code)] += lot.remaining_shares
            for (market, code), shares in by_sec.items():
                entry.day_start_shares[(cycle_key, trading_date, market, code)] = shares

    def day_start_positions(
        self,
        unit_ids: tuple[str, ...] = (),
        *,
        as_of: date | None = None,
    ) -> dict[PositionKey, int]:
        """
        返回指定交易日的日初持仓股数映射；尚未发生首笔成交的证券沿用当前持仓。
        """
        today = as_of or self._clock.now().astimezone(BEIJING).date()
        target_ids = unit_ids if unit_ids else tuple(self._unit_order)
        snapshots: dict[PositionKey, int] = {}
        for uid in target_ids:
            entry = self._units.get(uid)
            if entry is None:
                continue
            cycle_key = entry.cycle_id or ""
            for (cid, day, market, code), shares in entry.day_start_shares.items():
                if cid == cycle_key and day == today:
                    sec = Security("SH" if market == "SH" else "SZ", code)
                    snapshots[PositionKey(uid, sec)] = shares
        for pos in self.positions(target_ids, as_of=today):
            snapshots.setdefault(pos.position, pos.shares)
        return snapshots

    def context(
        self,
        position: PositionKey,
        as_of: date,
        last: Decimal | None,
        *,
        need_held_days: bool = True,
        held_days_fn: Callable[[date, date], int] | None = None,
    ) -> PositionContext:
        """
        计算指定持仓的含费加权成本、最早买入日、持有交易日数与当前收益率。
        """
        pos_lots = [lot for lot in self.lots((position.unit_id,)) if lot.position == position]
        if not pos_lots:
            raise Rejected(Problem("missing_input", "单元没有此证券的剩余批次", subject=position))
        if any(lot.trading_date > as_of for lot in pos_lots) or (
            last is not None and (not last.is_finite() or last <= ZERO)
        ):
            raise Rejected(Problem("invalid", "持仓判定日或当前价格无效", subject=position))
        total_shares = sum(lot.remaining_shares for lot in pos_lots)
        cost = sum((lot.remaining_amount + lot.remaining_fee for lot in pos_lots), ZERO) / total_shares
        bought = pos_lots[0].trading_date
        resolver = held_days_fn or self._held_days_fn
        held_days: int | None = None
        if need_held_days:
            if resolver is None:
                raise Rejected(Problem("missing_input", "缺少交易日历持有日数计算器", subject=position))
            held_days = resolver(bought, as_of)
        return PositionContext(
            position,
            cost,
            bought,
            held_days,
            (last / cost - Decimal(1)) if last is not None else None,
        )

    def _require_simulated(self, unit_id: str, cycle_id: str | None = None) -> _UnitEntry:
        entry = self._require_entry(unit_id)
        if entry.environment != "simulated" or entry.archived:
            raise Rejected(Problem("blocked", "此操作仅适用于未归档的虚拟交易单元"))
        if cycle_id is not None and cycle_id != entry.cycle_id:
            raise Rejected(Problem("blocked", "模拟周期已变更，请刷新后重试"))
        return entry

    def adjust_cash(
        self,
        unit_id: str,
        amount: Decimal,
        *,
        cycle_id: str | None = None,
        at: datetime | None = None,
    ) -> Unit:
        """
        调整虚拟单元当前周期现金余额；减少金额不得超过未预占余额。
        """
        if not amount.is_finite() or not amount or amount % CENT:
            raise Rejected(Problem("invalid", "调整金额须非零且精确到分"))
        entry = self._require_simulated(unit_id, cycle_id)
        projected = self._project_unit(entry)
        balance = projected.cash + amount
        if amount < ZERO and balance < projected.reserved_cash:
            raise Rejected(Problem("insufficient_assets", "减少金额不能超过未冻结现金"))
        entry.cash = balance
        cycle = entry.active_cycle
        if cycle is not None:
            cycle.adjustments.append(CashAdjustment(at or self._clock.now(), amount, balance))
        return self._project_unit(entry)

    def reset_simulation_cycle(
        self,
        unit_id: str,
        initial_cash: Decimal,
        *,
        cycle_id: str | None = None,
        at: datetime | None = None,
        paused: bool = True,
        next_cycle_id: str | None = None,
    ) -> Unit:
        """
        结束虚拟单元当前模拟周期、释放活动预占与清仓旧周期批次，并以指定初始资金开启新周期。
        """
        entry = self._require_simulated(unit_id, cycle_id)
        now = at or self._clock.now()
        for oid, res in list(entry.reservations.items()):
            if res.status == "active":
                entry.reservations[oid] = replace(res, cash=ZERO, shares=0, status="released")
        old_cycle = entry.active_cycle
        if old_cycle is not None:
            old_cycle.ended_at = now
            old_cycle.closing_cash = entry.cash
        entry.lots.clear()
        entry.cash = initial_cash
        entry.daily_position_limit_pct = None
        entry.daily_limit_date = None
        entry.cycles.append(
            _CycleRecord(
                cycle_id=next_cycle_id or uuid4().hex,
                started_at=now,
                initial_cash=initial_cash,
                paused=paused,
            )
        )
        return self._project_unit(entry)

    def resume_simulation(self, unit_id: str, *, cycle_id: str | None = None) -> Unit:
        """
        恢复虚拟单元当前周期的新委托提交许可。
        """
        entry = self._require_simulated(unit_id, cycle_id)
        cycle = entry.active_cycle
        if cycle is not None:
            cycle.paused = False
        return self._project_unit(entry)

    def cycles(self, unit_id: str) -> tuple[SimulationCycle, ...]:
        """
        按倒序返回虚拟单元的历次模拟周期明细与已实现盈亏。
        """
        entry = self._require_entry(unit_id)
        if entry.environment != "simulated":
            raise Rejected(Problem("invalid", "实盘单元没有模拟周期"))
        result: list[SimulationCycle] = []
        for cycle in reversed(entry.cycles):
            cash = cycle.closing_cash if cycle.closing_cash is not None else entry.cash
            result.append(
                SimulationCycle(
                    cycle_id=cycle.cycle_id,
                    started_at=cycle.started_at,
                    ended_at=cycle.ended_at,
                    initial_cash=cycle.initial_cash,
                    cash=cash,
                    net_adjustment=sum((a.amount for a in cycle.adjustments), ZERO),
                    realized_pnl=cycle.realized_pnl,
                    adjustments=tuple(cycle.adjustments),
                    trades=tuple(cycle.trades),
                )
            )
        return tuple(result)

    def archive_unit(self, unit_id: str, *, external_references: Sequence[str] = ()) -> Unit:
        """
        归档交易单元；存在资产、活动预占、差异或外部引用时拒绝归档。
        """
        entry = self._require_entry(unit_id)
        unit = self._project_unit(entry)
        reasons = [b.message for b in unit.blockers]
        if unit.environment == "live" and (unit.cash or unit.occupied_holding_quota or unit.reserved_cash):
            reasons.append("仍有资产或原单占用")
        if unit.environment == "simulated" and any(r.status == "active" for r in entry.reservations.values()):
            reasons.append("仍有模拟原单占用")
        reasons.extend(external_references)
        if reasons:
            raise Rejected(Problem("blocked", "不能归档：" + "；".join(reasons)))
        entry.archived = True
        return self._project_unit(entry)

    def reserve(
        self,
        order_id: str,
        plan: Plan,
        account: AccountResources | None = None,
        *,
        as_of: date | None = None,
    ) -> Reservation:
        """
        校验资产与风控约束后为指定原单登记活动资金或份额预占。
        """
        pos = plan.position
        entry = self._require_entry(pos.unit_id)
        unit = self._project_unit(entry)
        scoped_reservations = (
            self.active_reservations(environment="live") if account is not None else tuple(entry.reservations.values())
        )
        holding = next((p for p in self.positions((pos.unit_id,), as_of=as_of) if p.position == pos), None)
        cash, shares = check_submission_constraints(
            unit=unit,
            plan=plan,
            holding=holding,
            scoped_reservations=scoped_reservations,
            account=account,
        )
        reservation = Reservation(uuid4().hex, order_id, pos, cash, shares, "active")
        entry.reservations[order_id] = reservation
        entry.reservation_plans[order_id] = plan
        return reservation

    def check_reserved_submission(
        self,
        order_id: str,
        plan: Plan,
        account: AccountResources,
        *,
        as_of: date | None = None,
    ) -> AccountResources:
        """
        复查已预占原单的资源约束与固定预占金额/股数是否一致。
        """
        pos = plan.position
        entry = self._require_entry(pos.unit_id)
        unit = self._project_unit(entry)
        holding = next((p for p in self.positions((pos.unit_id,), as_of=as_of) if p.position == pos), None)
        cash, shares = check_submission_constraints(
            unit=unit,
            plan=plan,
            holding=holding,
            scoped_reservations=self.active_reservations(environment="live"),
            account=account,
            order_id=order_id,
        )
        existing = entry.reservations.get(order_id)
        existing_plan = entry.reservation_plans.get(order_id)
        if (
            existing is None
            or existing.status != "active"
            or existing_plan is None
            or existing_plan.plan_id != plan.plan_id
            or (existing.cash, existing.shares) != (cash, shares)
        ):
            raise Rejected(Problem("blocked", "原单的固定资源预占已变化"))
        return account

    def apply_fill(
        self,
        plan: Plan,
        fill: Fill,
        previous_shares: int,
        previous_amount: Decimal,
        *,
        allow_same_day_etf: bool | None = None,
        buy_same_day_sellable: bool | None = None,
    ) -> FillSettlement:
        """
        记入一笔已确认成交：自动冻结当日日初持仓、计算累计差额费用、更新现金/批次/FIFO 消耗与剩余预占。
        """
        pos = plan.position
        entry = self._require_entry(pos.unit_id)
        if plan.cycle_id is not None:
            res_plan = entry.reservation_plans.get(fill.order_id)
            res = entry.reservations.get(fill.order_id)
            if (
                entry.cycle_id != plan.cycle_id
                or res is None
                or res.status != "active"
                or res_plan is None
                or res_plan.plan_id != plan.plan_id
            ):
                raise Rejected(Problem("blocked", "模拟成交不属于当前周期的活动委托"))
        cycle_key = plan.cycle_id or ""
        day_key = (cycle_key, fill.trading_date, pos.security.market, pos.security.code)
        if day_key not in entry.day_start_shares:
            entry.day_start_shares[day_key] = sum(
                lot.remaining_shares for lot in entry.lots if lot.remaining_shares > 0 and lot.position == pos
            )
        settlement = compute_fill_settlement(
            plan=plan,
            fill=fill,
            previous_shares=previous_shares,
            previous_amount=previous_amount,
            unit_cash=entry.cash,
            unit_lots=entry.lots,
            allow_same_day_etf=(plan.environment == "live") if allow_same_day_etf is None else allow_same_day_etf,
            buy_same_day_sellable=buy_same_day_sellable,
        )
        entry.cash = settlement.unit_cash
        if settlement.new_lot is not None:
            entry.lots.append(settlement.new_lot)
        if settlement.lot_consumptions:
            updates_by_id = {c.lot_id: c for c in settlement.lot_consumptions}
            next_lots: list[Lot] = []
            for lot in entry.lots:
                upd = updates_by_id.get(lot.lot_id)
                if upd is None:
                    next_lots.append(lot)
                elif upd.remaining_shares > 0:
                    next_lots.append(
                        replace(
                            lot,
                            remaining_shares=upd.remaining_shares,
                            remaining_amount=upd.remaining_amount,
                            remaining_fee=upd.remaining_fee,
                        )
                    )
            entry.lots = next_lots
        existing_res = entry.reservations.get(fill.order_id)
        if existing_res is not None:
            entry.reservations[fill.order_id] = replace(
                existing_res,
                cash=settlement.reserved_cash,
                shares=settlement.reserved_shares,
                status=settlement.reservation_status,
            )
        cycle = entry.active_cycle
        if cycle is not None and plan.cycle_id == cycle.cycle_id:
            cycle.trades.append(
                SimulationTrade(
                    order_id=fill.order_id,
                    fill_id=fill.fill_id,
                    trading_date=fill.trading_date,
                    security=pos.security,
                    side=plan.side,
                    shares=fill.shares,
                    amount=fill.amount,
                    fee=settlement.fee,
                )
            )
            if plan.side == "sell":
                cycle.realized_pnl += fill.amount - settlement.fee - settlement.cost_removed
        return settlement

    def release_remainder(self, order_id: str) -> None:
        """
        释放指定原单尚未成交的剩余预占；已释放或已消耗时幂等返回。
        """
        for entry in self._units.values():
            res = entry.reservations.get(order_id)
            if res is not None:
                if res.status == "active":
                    entry.reservations[order_id] = replace(res, cash=ZERO, shares=0, status="released")
                return
        raise Rejected(Problem("not_found", "找不到原单预占"))

    def apply_corporate_actions(
        self,
        trading_date: date,
        actions_by_security: Mapping[tuple[str, str], Sequence[CorporateAction]],
        *,
        subscribe_rights: bool = False,
        resolve_name: Callable[[Security], str | None] | None = None,
    ) -> tuple[DividendSettlement, ...]:
        """
        在交易日盘前对各单元隔夜持仓结算当日生效的现金分红、送转股与可选配股。

        现金分红按税前全额四舍五入到分计入单元可用现金；送转股按全仓向下取整后分配至各原批次并将余股补入最早批次，
        完整保留各批次原始买入日、投入成本与可卖属性；配股默认放弃，仅当 `subscribe_rights=True` 且单元可用现金充足时按原配股价认购。
        """
        records: list[DividendSettlement] = []
        for uid in self._unit_order:
            entry = self._units[uid]
            by_sec: dict[tuple[str, str], list[tuple[int, Lot]]] = defaultdict(list)
            for idx, lot in enumerate(entry.lots):
                if lot.remaining_shares > 0 and lot.trading_date < trading_date:
                    by_sec[(lot.position.security.market, lot.position.security.code)].append((idx, lot))
            for sec_key in sorted(by_sec):
                raw_actions = actions_by_security.get(sec_key)
                if not raw_actions:
                    continue
                aggregated = _aggregate_ex_date_actions(raw_actions, trading_date)
                if aggregated is None:
                    continue
                cash_per_10, bonus_per_10, rights_per_10, rights_price = aggregated
                fifo_lots = sorted(by_sec[sec_key], key=lambda pair: (pair[1].trading_date, pair[0]))
                base_shares = sum(lot.remaining_shares for _, lot in fifo_lots)
                if base_shares <= 0:
                    continue

                cash_payout = (
                    (Decimal(base_shares) * cash_per_10 / _TEN).quantize(CENT, rounding=ROUND_HALF_UP)
                    if cash_per_10 > ZERO
                    else Decimal("0.00")
                )
                if cash_payout > ZERO:
                    entry.cash += cash_payout

                total_added = 0
                if bonus_per_10 > ZERO:
                    ratio = bonus_per_10 / _TEN
                    total_added = int((Decimal(base_shares) * ratio).to_integral_value(rounding=ROUND_FLOOR))
                    if total_added > 0:
                        lot_adds = [
                            int((Decimal(lot.remaining_shares) * ratio).to_integral_value(rounding=ROUND_FLOOR))
                            for _, lot in fifo_lots
                        ]
                        lot_adds[0] += total_added - sum(lot_adds)
                        for (lot_idx, lot), add_qty in zip(fifo_lots, lot_adds, strict=True):
                            if add_qty > 0:
                                entry.lots[lot_idx] = replace(lot, remaining_shares=lot.remaining_shares + add_qty)

                rights_subscribed = 0
                rights_cost = ZERO
                if subscribe_rights and rights_per_10 > ZERO and rights_price > ZERO:
                    rights_qty = int(
                        (Decimal(base_shares) * rights_per_10 / _TEN).to_integral_value(rounding=ROUND_FLOOR)
                    )
                    if rights_qty > 0:
                        cost = (Decimal(rights_qty) * rights_price).quantize(CENT, rounding=ROUND_HALF_UP)
                        available_cash = max(ZERO, entry.cash - self._project_unit(entry).reserved_cash)
                        if available_cash >= cost:
                            entry.cash -= cost
                            rights_subscribed = rights_qty
                            rights_cost = cost
                            first_pos = fifo_lots[0][1].position
                            entry.lots.append(
                                Lot(
                                    lot_id=uuid4().hex,
                                    position=first_pos,
                                    trading_date=trading_date,
                                    remaining_shares=rights_qty,
                                    remaining_amount=cost,
                                    remaining_fee=ZERO,
                                    fill_id=None,
                                    same_day_sellable=False,
                                )
                            )

                if cash_payout <= ZERO and total_added <= 0 and rights_subscribed <= 0:
                    continue
                first_sec = fifo_lots[0][1].position.security
                named = next(
                    (lot.position.security.name for _, lot in reversed(fifo_lots) if lot.position.security.name),
                    None,
                )
                resolved = resolve_name(first_sec) if named is None and resolve_name is not None else None
                display_sec = Security(first_sec.market, first_sec.code, named or resolved)
                records.append(
                    DividendSettlement(
                        unit_id=uid,
                        security=display_sec,
                        ex_date=trading_date,
                        base_shares=base_shares,
                        cash_dividend_per_10=cash_per_10,
                        bonus_shares_per_10=bonus_per_10,
                        cash_payout=cash_payout,
                        added_shares=total_added,
                        rights_shares_per_10=rights_per_10,
                        rights_price=rights_price,
                        rights_subscribed_shares=rights_subscribed,
                        rights_cost=rights_cost,
                    )
                )
        return tuple(records)


__all__ = [
    "FillSettlement",
    "LedgerState",
    "build_allocated_lots",
    "check_submission_constraints",
    "compute_fill_settlement",
    "compute_positions",
    "plan_lot_consumptions",
    "validate_unit_config",
]
