"""
单账户下各交易单元的资产归属、账本记账与原单占用。管理命令开启短事务，执行侧与账户侧参与者显式共享传入的受限事务句柄。
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

from contracts.common import BEIJING, ChangeTopic, Clock, PositionKey, Problem, Rejected, Security, market_for
from contracts.data import MarketData
from contracts.execution import Plan
from contracts.ledger import (
    MISSING_VALUATION,
    TRADING_MODE_STRICTNESS,
    AccountHolding,
    AccountResources,
    AccountSnapshot,
    CashAdjustment,
    CashSync,
    DifferenceCode,
    FeeRule,
    Lot,
    Reservation,
    SimulationCycle,
    TradingEnvironment,
    TradingMode,
    Unit,
    UnitBlocker,
    UnitConfig,
    UnitManualRiskOverride,
    UnitRiskChange,
    UnitRiskConstraint,
    compute_unit_risk_metrics,
    difference_blocker,
    submission_blockers,
    synthesize_unit_risk,
)
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.workbench import Allocation, AllocationView, Unassigned
from storage.account_state import bump_resource_revision
from storage.portfolio import ActiveCycleBaseline, ExternalLotDeduction, LedgerPosting, PortfolioStore

from .book import ZERO
from .external import ExternalSettlement
from .settlement import CENT
from .valuation import compute_unit_pnl_and_drawdown

DEFAULT_SIMULATION_FEE = FeeRule(Decimal("0.00025"), Decimal(5), Decimal("0.00001"), Decimal("0.0005"))
_ONE = Decimal(1)
_SIM_RESET_PAUSE_NOTE = "模拟重置后暂停委托"
__all__ = ["DEFAULT_SIMULATION_FEE", "MISSING_VALUATION", "WorkbenchLedger", "compute_unit_risk_metrics"]


def _check_config(config: UnitConfig) -> None:
    if not config.name.strip() or config.max_holdings < 1:
        raise Rejected(Problem("invalid", "单元名称或持股名额无效"))
    pct = config.max_single_position_pct
    if pct is not None and (not pct.is_finite() or pct <= ZERO or pct > _ONE):
        raise Rejected(Problem("invalid", "单股最大仓位上限须在 0 到 100% 之间（不含 0%）"))
    total_pct = config.max_total_position_pct
    if not total_pct.is_finite() or total_pct <= ZERO or total_pct > _ONE:
        raise Rejected(Problem("invalid", "最大总仓位上限须在 0 到 100% 之间（不含 0%）"))
    default_pct = config.default_total_position_pct
    if default_pct is not None and (not default_pct.is_finite() or default_pct <= ZERO or default_pct > total_pct):
        raise Rejected(Problem("invalid", "日初默认总仓位上限须大于 0 且不超过最大总仓位上限"))
    if config.default_trading_mode not in TRADING_MODE_STRICTNESS:
        raise Rejected(Problem("invalid", "日初默认交易模式无效"))


class WorkbenchLedger(ExternalSettlement):
    """
    日历与类型化账本存储由组装方注入；构造时不访问数据库。
    管理命令直接写入，不保存请求收据：创建类重试至多多出可见的重复资源，
    重复确认同一份预览不会重复分配资产。账本不依赖账户核对模块或账户域表。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        market: MarketData,
        clock: Clock,
        *,
        store: PortfolioStore | None = None,
        unit_references: Callable[[ReadTx, str], tuple[str, ...]] | None = None,
        end_simulation_cycle: Callable[[WriteTx, str, str], None] | None = None,
        on_unit_risk_mode_changed: Callable[[WriteTx, str, TradingMode], None] | None = None,
    ) -> None:
        self.uow = uow
        self.market = market
        self.clock = clock
        self.store = store or PortfolioStore()
        self.unit_references = unit_references
        self.end_simulation_cycle = end_simulation_cycle
        self.on_unit_risk_mode_changed = on_unit_risk_mode_changed
        self._unit_risk_listeners: list[Callable[[WriteTx, UnitRiskChange], None]] = []
        self._unit_risk_committed_listeners: list[Callable[[UnitRiskChange], None]] = []

    def add_unit_risk_listener(
        self,
        listener: Callable[[WriteTx, UnitRiskChange], None],
        *,
        on_committed: Callable[[UnitRiskChange], None] | None = None,
    ) -> None:
        """
        注册事务内单元最终生效风控状态变更监听器；可选传入事务提交后回调。
        """
        self._unit_risk_listeners.append(listener)
        if on_committed is not None:
            self._unit_risk_committed_listeners.append(on_committed)

    def units(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, environment: TradingEnvironment | None = None
    ) -> tuple[Unit, ...]:
        """
        按稳定顺序返回单元；空筛选表示账户内全部单元，可按交易环境过滤。
        """
        return self._units_at(tx, unit_ids, self.clock.now().astimezone(BEIJING).date(), environment)

    def _units_at(
        self, tx: ReadTx, unit_ids: tuple[str, ...], today: date, environment: TradingEnvironment | None = None
    ) -> tuple[Unit, ...]:
        records = self.store.list_units(tx, unit_ids, environment=environment)
        if not records:
            return ()
        scoped_ids = tuple(record.unit_id for record in records) if environment is not None else unit_ids
        holdings: defaultdict[str, set[Security]] = defaultdict(set)
        reserved: defaultdict[str, Decimal] = defaultdict(lambda: ZERO)
        blockers = self.store.list_unit_differences(tx)
        overrides = self.store.list_unit_risk_overrides(tx, scoped_ids)
        constraints = self.store.list_unit_risk_constraints(tx, scoped_ids)
        for lot in self.lots(tx, scoped_ids):
            holdings[lot.position.unit_id].add(lot.position.security)
        for r in self.store.list_active_unit_reservations(tx, scoped_ids):
            if r.cash:
                holdings[r.position.unit_id].add(r.position.security)
                reserved[r.position.unit_id] += r.cash
        result: list[Unit] = []
        for record in records:
            mode, cap, active_override, active_constraints = synthesize_unit_risk(
                record.config,
                overrides.get(record.unit_id),
                constraints.get(record.unit_id, ()),
                today,
            )
            result.append(
                Unit(
                    record.unit_id,
                    record.config,
                    record.archived,
                    record.cash,
                    reserved[record.unit_id],
                    len(holdings[record.unit_id]),
                    blockers.get(record.unit_id, ()),
                    record.environment,
                    record.fee_rule,
                    record.cycle_id,
                    mode,
                    cap,
                    active_override,
                    active_constraints,
                )
            )
        return tuple(result)

    def fill_fees_in_tx(self, tx: ReadTx, fill_ids: Sequence[str] = ()) -> dict[str, Decimal]:
        """
        在调用方只读事务快照内读取已入账成交的费用增量映射（元），供全局成交视图组合使用。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param fill_ids: 可选的本地成交身份序列；为空时返回全部已记账成交费用。
        :return: fill_id 到费用金额（元）的映射。
        """
        return self.store.list_fill_fees(tx, fill_ids)

    def ledger_postings_in_tx(self, tx: ReadTx, unit_ids: Sequence[str] = ()) -> tuple[LedgerPosting, ...]:
        """
        在调用方只读事务快照内按入账次序读取活动账本成交记账明细，供总览交易数据分析使用。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param unit_ids: 可选单元身份过滤序列；为空时返回全部单元记录。
        :return: 按入账先后排序的 LedgerPosting 元组。
        """
        return self.store.list_ledger_postings(tx, unit_ids)

    def active_cycle_baselines_in_tx(self, tx: ReadTx, unit_ids: Sequence[str] = ()) -> dict[str, ActiveCycleBaseline]:
        """
        在调用方只读事务快照内读取虚拟单元当前活动周期的本金基准。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param unit_ids: 可选单元身份过滤序列；为空时返回全部虚拟单元活动周期。
        :return: unit_id 到 ActiveCycleBaseline 的映射。
        """
        return self.store.list_active_cycle_baselines(tx, unit_ids)

    def active_unit_reservations_in_tx(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Reservation, ...]:
        """
        在调用方只读事务快照内读取活动状态的在途预占记录。
        """
        return self.store.list_active_unit_reservations(tx, unit_ids)

    def active_lots_in_tx(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Lot, ...]:
        """
        在调用方只读事务快照内读取活动持仓批次（模拟单元自动限定在当前未结束周期）。
        """
        return self.store.list_active_lots(tx, unit_ids)

    def cycle_adjustments_on_date_in_tx(self, tx: ReadTx, cycle_id: str, trading_date: date) -> Decimal:
        """
        在调用方只读事务快照内读取指定模拟周期在目标北京自然日的资金调整净额（元）。
        """
        return self.store.sum_cycle_adjustments_on_date(tx, cycle_id, trading_date)

    def unit_valuation_securities_in_tx(
        self, tx: ReadTx, unit: Unit, today: date, *, include_today_postings: bool
    ) -> tuple[Security, ...]:
        """
        在调用方只读事务快照内收集单元盈亏与回撤估值所需的去重证券列表。
        """
        active_lots = self.store.list_active_lots(tx, (unit.unit_id,))
        secs = [lot.position.security for lot in active_lots if lot.remaining_shares > 0]
        if include_today_postings:
            postings = self.store.list_ledger_postings(tx, (unit.unit_id,))
            secs.extend(p.security for p in postings if p.trading_date == today)
        return tuple(dict.fromkeys(secs))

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
    ) -> tuple[Decimal | None, Decimal | None, str | None]:
        """
        在调用方只读事务快照内复用账本 FIFO 记账与净值曲线口径计算单元当日盈亏比例与当前回撤（0..1 小数）。
        """
        postings = self.store.list_ledger_postings(tx, (unit.unit_id,))
        active_lots = self.store.list_active_lots(tx, (unit.unit_id,))
        baseline = (
            self.store.list_active_cycle_baselines(tx, (unit.unit_id,)).get(unit.unit_id)
            if unit.environment == "simulated"
            else None
        )
        today_adj = (
            self.store.sum_cycle_adjustments_on_date(tx, unit.cycle_id, today)
            if unit.environment == "simulated" and unit.cycle_id is not None
            else ZERO
        )
        return compute_unit_pnl_and_drawdown(
            unit=unit,
            postings=postings,
            active_lots=active_lots,
            cycle_baseline=baseline,
            today_adjustment=today_adj,
            prices=prices,
            previous_closes=previous_closes,
            today=today,
            need_today_pnl=need_today_pnl,
            need_drawdown=need_drawdown,
        )

    def change_revisions_in_tx(self, tx: ReadTx) -> dict[ChangeTopic, int]:
        """
        在调用方只读事务快照内读取工作台主题变更版本号。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :return: 变更主题到整数版本号的映射。
        """
        return self.store.read_change_revisions(tx)

    def get_unit(self, tx: ReadTx, unit_id: str) -> Unit:
        """
        读取单个稳定身份，不把未知单元作为空单元。
        """
        units = self.units(tx, (unit_id,))
        if not units:
            raise Rejected(Problem("not_found", "找不到交易单元"))
        return units[0]

    def create_unit(
        self, config: UnitConfig, *, environment: TradingEnvironment = "live", initial_cash: Decimal | None = None
    ) -> Unit:
        """
        实盘从零资产开始，虚拟单元从指定资金和空仓开始。
        """
        with self.uow.write() as tx:
            return self._create_unit(tx, config, environment, initial_cash)

    def copy_unit(self, unit_id: str, name: str, environment: TradingEnvironment, initial_cash: Decimal | None) -> Unit:
        """
        仅复制配置，虚拟单元间复制时同时带入独立费用规则。
        """
        with self.uow.write() as tx:
            source = self.get_unit(tx, unit_id)
            return self._create_unit(tx, replace(source.config, name=name), environment, initial_cash, source.fee_rule)

    def _create_unit(
        self,
        tx: WriteTx,
        config: UnitConfig,
        environment: TradingEnvironment,
        initial_cash: Decimal | None,
        copied_fee: FeeRule | None = None,
    ) -> Unit:
        _check_config(config)
        cash = ZERO
        rule = None
        if environment == "simulated":
            rule = copied_fee or self.store.get_fee_rule(tx) or DEFAULT_SIMULATION_FEE
            cash = initial_cash if initial_cash is not None else Decimal(1_000_000)
        elif initial_cash is not None:
            raise Rejected(Problem("invalid", "实盘资金须从已核对的未分配现金归属"))
        uid = uuid4().hex
        self.store.create_unit(tx, uid, config, environment=environment, cash=cash, fee_rule=rule)
        if environment == "simulated":
            self.store.start_cycle(tx, uid, uuid4().hex, self.clock.now(), cash)
        return self.get_unit(tx, uid)

    def _simulation(self, tx: ReadTx, unit_id: str, cycle_id: str | None = None) -> Unit:
        unit = self.get_unit(tx, unit_id)
        if unit.environment != "simulated" or unit.archived:
            raise Rejected(Problem("blocked", "此操作仅适用于未归档的虚拟交易单元"))
        if cycle_id is not None and cycle_id != unit.cycle_id:
            raise Rejected(Problem("blocked", "模拟周期已变更，请刷新后重试"))
        return unit

    def reset_simulation(self, unit_id: str, cycle_id: str, initial_cash: Decimal) -> Unit:
        """
        同一事务内结束本单元的旧周期并开启空仓新周期，同时暂停委托直至人工恢复。
        """
        with self.uow.write() as tx:
            unit = self._simulation(tx, unit_id, cycle_id)
            at = self.clock.now()
            today = at.astimezone(BEIJING).date()
            if self.end_simulation_cycle:
                self.end_simulation_cycle(tx, unit_id, cycle_id)
            for reservation in self.reservations(tx, (unit_id,)):
                if reservation.status == "active":
                    self.release_remainder(tx, reservation.order_id)
            self.store.end_cycle(tx, cycle_id, at, unit.cash)
            self.store.start_cycle(tx, unit_id, uuid4().hex, at, initial_cash)
            changes = self.rollover_unit_risk_in_tx(tx, today)
            self.store.save_unit_risk_override(
                tx,
                unit_id,
                UnitManualRiskOverride("paused", None, today, True, at, _SIM_RESET_PAUSE_NOTE, until_cleared=True),
            )
            updated = self.get_unit(tx, unit_id)
            change = self._notify_risk_change(tx, unit, updated)
        self.emit_unit_risk_changes(changes)
        self._emit_risk_committed(change)
        return updated

    def rollover_unit_risk_in_tx(self, tx: WriteTx, today: date) -> list[UnitRiskChange]:
        """
        原子结转过期约束和人工覆写；清理记录与计划失效、事件入队共同提交，重复调用不再通知。
        """
        expiring = self.store.expiring_unit_risk_dates(tx, today)
        if not expiring:
            return []
        previous = {
            unit.unit_id: unit
            for day in set(expiring.values())
            for unit in self._units_at(tx, tuple(uid for uid, prior in expiring.items() if prior == day), day)
        }
        self.store.prune_expired_unit_risk_state(tx, today)
        changes = []
        for unit in self._units_at(tx, tuple(expiring), today):
            change = self._notify_risk_change(tx, previous[unit.unit_id], unit)
            if change is not None:
                changes.append(change)
        return changes

    def _invalidate_for_mode_change(
        self,
        tx: WriteTx,
        unit_id: str,
        previous_mode: TradingMode,
        updated_mode: TradingMode,
    ) -> None:
        if updated_mode == previous_mode or updated_mode == "allow_all":
            return
        if self.on_unit_risk_mode_changed is not None:
            self.on_unit_risk_mode_changed(tx, unit_id, updated_mode)

    def _emit_risk_committed(self, change: UnitRiskChange | None) -> None:
        if change is None:
            return
        for listener in self._unit_risk_committed_listeners:
            listener(change)

    def emit_unit_risk_changes(self, changes: Sequence[UnitRiskChange]) -> None:
        """
        在调用方写事务提交后通知已注册的风控变更提交后监听器。
        """
        for change in changes:
            self._emit_risk_committed(change)

    def _notify_risk_change(
        self,
        tx: WriteTx,
        previous: Unit,
        updated: Unit,
        *,
        workflow_id: str | None = None,
        entry_id: str | None = None,
        run_id: str | None = None,
    ) -> UnitRiskChange | None:
        self._invalidate_for_mode_change(
            tx, updated.unit_id, previous.effective_trading_mode, updated.effective_trading_mode
        )
        if (
            updated.effective_trading_mode == previous.effective_trading_mode
            and updated.effective_total_position_pct == previous.effective_total_position_pct
        ):
            return None
        change = UnitRiskChange(
            unit_id=updated.unit_id,
            previous_mode=previous.effective_trading_mode,
            new_mode=updated.effective_trading_mode,
            previous_cap=previous.effective_total_position_pct,
            new_cap=updated.effective_total_position_pct,
            active_constraints=updated.risk_constraints,
            workflow_id=workflow_id,
            entry_id=entry_id,
            run_id=run_id,
        )
        for listener in self._unit_risk_listeners:
            listener(tx, change)
        return change

    def set_unit_risk_override(
        self,
        unit_id: str,
        *,
        trading_mode: TradingMode | None,
        total_position_pct: Decimal | None,
        locked_today: bool = True,
        note: str = "",
    ) -> Unit:
        """
        写入指定交易单元的当日人工风控覆写；默认锁定至当日收盘，上限在合成时受永久最大总仓位封顶。
        """
        if trading_mode is not None and trading_mode not in TRADING_MODE_STRICTNESS:
            raise Rejected(Problem("invalid", "交易模式无效"))
        if total_position_pct is not None and (
            not total_position_pct.is_finite() or total_position_pct <= ZERO or total_position_pct > _ONE
        ):
            raise Rejected(Problem("invalid", "总仓位上限须在 0 到 100% 之间（不含 0%）"))
        change: UnitRiskChange | None = None
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            if unit.archived:
                raise Rejected(Problem("blocked", "已归档单元不能修改风控状态"))
            at = self.clock.now()
            today = at.astimezone(BEIJING).date()
            changes = self.rollover_unit_risk_in_tx(tx, today)
            self.store.save_unit_risk_override(
                tx,
                unit_id,
                UnitManualRiskOverride(trading_mode, total_position_pct, today, locked_today, at, note),
            )
            updated = self.get_unit(tx, unit_id)
            change = self._notify_risk_change(tx, unit, updated)
        self.emit_unit_risk_changes(changes)
        self._emit_risk_committed(change)
        return updated

    def clear_unit_risk_override(self, unit_id: str) -> Unit:
        """
        清除指定交易单元的人工风控覆写，使其立即回落至有效工作流约束或日初默认状态。
        """
        change: UnitRiskChange | None = None
        with self.uow.write() as tx:
            previous = self.get_unit(tx, unit_id)
            today = self.clock.now().astimezone(BEIJING).date()
            changes = self.rollover_unit_risk_in_tx(tx, today)
            self.store.delete_unit_risk_override(tx, unit_id)
            updated = self.get_unit(tx, unit_id)
            change = self._notify_risk_change(tx, previous, updated)
        self.emit_unit_risk_changes(changes)
        self._emit_risk_committed(change)
        return updated

    def clear_unit_risk_constraint(self, unit_id: str, workflow_id: str, entry_id: str) -> Unit:
        """
        手动移除指定触发入口对该交易单元写入的风控约束。
        """
        change: UnitRiskChange | None = None
        with self.uow.write() as tx:
            previous = self.get_unit(tx, unit_id)
            today = self.clock.now().astimezone(BEIJING).date()
            changes = self.rollover_unit_risk_in_tx(tx, today)
            self.store.delete_unit_risk_constraint(tx, unit_id, workflow_id, entry_id)
            updated = self.get_unit(tx, unit_id)
            change = self._notify_risk_change(tx, previous, updated)
        self.emit_unit_risk_changes(changes)
        self._emit_risk_committed(change)
        return updated

    def apply_entry_unit_risk_constraints_in_tx(
        self,
        tx: WriteTx,
        *,
        workflow_id: str,
        entry_id: str,
        run_id: str,
        constraints: Mapping[str, UnitRiskConstraint],
        out_changes: list[UnitRiskChange] | None = None,
    ) -> dict[str, tuple[Unit, Unit]]:
        """
        在同一写事务内按触发入口原子替换目标交易单元的风控约束，并在生效状态变化时触发监听回调。
        """
        if not constraints:
            return {}
        today = self.clock.now().astimezone(BEIJING).date()
        changes = self.rollover_unit_risk_in_tx(tx, today)
        if out_changes is not None:
            out_changes.extend(changes)
        transitions: dict[str, tuple[Unit, Unit]] = {}
        for uid, constraint in constraints.items():
            previous = self.get_unit(tx, uid)
            self.store.save_unit_risk_constraint(tx, constraint)
            updated = self.get_unit(tx, uid)
            change = self._notify_risk_change(
                tx, previous, updated, workflow_id=workflow_id, entry_id=entry_id, run_id=run_id
            )
            if change is not None and out_changes is not None:
                out_changes.append(change)
            transitions[uid] = (previous, updated)
        return transitions

    def reconcile_workflow_risk_constraints_in_tx(
        self,
        tx: WriteTx,
        workflow_id: str,
        keep_pairs: frozenset[tuple[str, str]],
        *,
        out_changes: list[UnitRiskChange] | None = None,
    ) -> int:
        """
        在同一写事务内清理工作流不再覆盖的 `(unit_id, entry_id)` 残留约束并重算受影响单元生效风控状态。
        """
        today = self.clock.now().astimezone(BEIJING).date()
        changes = self.rollover_unit_risk_in_tx(tx, today)
        if out_changes is not None:
            out_changes.extend(changes)
        existing = self.store.list_workflow_risk_constraints(tx, workflow_id)
        orphans = [c for c in existing if (c.unit_id, c.entry_id) not in keep_pairs]
        if not orphans:
            return 0
        affected_ids = tuple(dict.fromkeys(c.unit_id for c in orphans))
        before = {u.unit_id: u for u in self.units(tx, affected_ids)}
        for c in orphans:
            self.store.delete_unit_risk_constraint(tx, c.unit_id, workflow_id, c.entry_id)
        after = {u.unit_id: u for u in self.units(tx, affected_ids)}
        for uid in affected_ids:
            if uid in before and uid in after:
                change = self._notify_risk_change(tx, before[uid], after[uid], workflow_id=workflow_id)
                if change is not None and out_changes is not None:
                    out_changes.append(change)
        return len(orphans)

    def adjust_cash(self, unit_id: str, cycle_id: str, amount: Decimal) -> Unit:
        """
        只对当前周期调整资金，负数不得超过未预占余额。
        """
        if not amount.is_finite() or not amount or amount % CENT:
            raise Rejected(Problem("invalid", "调整金额须非零且精确到分"))
        with self.uow.write() as tx:
            unit = self._simulation(tx, unit_id, cycle_id)
            balance = unit.cash + amount
            if amount < 0 and balance < unit.reserved_cash:
                raise Rejected(Problem("insufficient_assets", "减少金额不能超过未冻结现金"))
            self.store.adjust_cash(tx, unit_id, cycle_id, CashAdjustment(self.clock.now(), amount, balance))
            return self.get_unit(tx, unit_id)

    def cycles(self, tx: ReadTx, unit_id: str) -> tuple[SimulationCycle, ...]:
        """
        查看虚拟单元历次周期，归档后仍可查。
        """
        if self.get_unit(tx, unit_id).environment != "simulated":
            raise Rejected(Problem("invalid", "实盘单元没有模拟周期"))
        return self.store.list_cycles(tx, unit_id)

    def set_unit_fee(self, unit_id: str, rule: FeeRule) -> Unit:
        """
        修改虚拟单元后续计划的独立费用规则。
        """
        with self.uow.write() as tx:
            self._simulation(tx, unit_id)
            self.store.update_unit_fee(tx, unit_id, rule)
            return self.get_unit(tx, unit_id)

    def edit_unit(self, unit_id: str, config: UnitConfig) -> Unit:
        """
        仅更新配置；新上限不能小于已占用的持股名额。
        """
        _check_config(config)
        change: UnitRiskChange | None = None
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            if unit.archived or config.max_holdings < unit.occupied_holding_quota:
                raise Rejected(Problem("blocked", "单元已归档或名额小于已有占用"))
            changes = self.rollover_unit_risk_in_tx(tx, self.clock.now().astimezone(BEIJING).date())
            self.store.update_unit_config(tx, unit_id, config)
            updated = self.get_unit(tx, unit_id)
            change = self._notify_risk_change(tx, unit, updated)
        self.emit_unit_risk_changes(changes)
        self._emit_risk_committed(change)
        return updated

    def archive_unit(self, unit_id: str) -> Unit:
        """
        在归档事务内核对资产、未决占用和有效引用，不删除历史；已归档单元重复归档保持不变。
        """
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            reasons = [b.message for b in unit.blockers]
            if unit.environment == "live" and (unit.cash or unit.occupied_holding_quota or unit.reserved_cash):
                reasons.append("仍有资产或原单占用")
            if unit.environment == "simulated" and any(r.status == "active" for r in self.reservations(tx, (unit_id,))):
                reasons.append("仍有模拟原单占用")
            if self.unit_references:
                reasons.extend(self.unit_references(tx, unit_id))
            if reasons:
                raise Rejected(Problem("blocked", "不能归档：" + "；".join(reasons)))
            self.store.archive_unit(tx, unit_id)
            return self.get_unit(tx, unit_id)

    def return_unit_cash(self, unit_id: str, amount: Decimal) -> Unit:
        """
        将单元内未预占现金转回未分配现金，不依赖完整现金核对通过。

        :param unit_id: 待转回现金的交易单元身份。
        :param amount: 转回金额，单位元，须大于零且精确到分。
        :return: 更新后的交易单元状态。
        :raises Rejected: 金额无效、单元已归档或超过单元未预占现金。
        """
        if not amount.is_finite() or amount <= ZERO:
            raise Rejected(Problem("invalid", "转回金额必须大于零"))
        if amount % CENT:
            raise Rejected(Problem("invalid", "转回金额须精确到分"))
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            if unit.archived or unit.environment != "live":
                raise Rejected(Problem("blocked", "只有未归档的实盘单元可转回未分配现金"))
            unreserved = max(ZERO, unit.cash - unit.reserved_cash)
            if amount > unreserved:
                raise Rejected(Problem("insufficient_assets", "转回金额不能超过单元未预占现金"))
            self.store.return_unit_cash(tx, unit.unit_id, unit.cash - amount, amount)
            bump_resource_revision(tx)
            return self.get_unit(tx, unit_id)

    def _assets(self, tx: ReadTx, account: AccountSnapshot) -> tuple[Unassigned, dict[str, list[UnitBlocker]]]:
        cash, sellable = self._resources(tx, account)
        units = {unit.unit_id: unit for unit in self.units(tx, ()) if unit.environment == "live"}
        owned_cash = sum((u.cash for u in units.values()), ZERO)
        differences: defaultdict[str, list[UnitBlocker]] = defaultdict(list)
        cash_code: DifferenceCode | None = None
        if account.available_cash is None or account.frozen_cash is None:
            cash_code = "cash_unavailable"
        elif account.available_cash + account.frozen_cash < owned_cash:
            cash_code = "cash_deficit"
        if cash_code is not None:
            for u in units.values():
                if cash_code == "cash_unavailable" or u.cash:
                    differences[u.unit_id].append(difference_blocker(cash_code))
        cash = max(ZERO, cash - sum((u.cash - u.reserved_cash for u in units.values()), ZERO))
        owned: Counter[Security] = Counter()
        owned_sellable: Counter[Security] = Counter()
        positions = (
            self.positions(tx, tuple(units), as_of=account.received_at.astimezone(BEIJING).date()) if units else ()
        )
        for p in positions:
            owned[p.position.security] += p.shares
            owned_sellable[p.position.security] += p.sellable_shares
        actual = {h.security: h.shares for h in account.holdings}
        for p in positions:
            s = p.position.security
            if actual.get(s, 0) < owned[s]:
                differences[p.position.unit_id].append(difference_blocker("holding_shortfall", s))
        holdings = tuple(
            AccountHolding(s, q - owned[s], min(q - owned[s], max(0, sellable[s] - owned_sellable[s])))
            for s, q in actual.items()
            if q > owned[s]
        )
        return Unassigned(
            account_snapshot_id=account.account_snapshot_id,
            snapshot_received_at=account.received_at,
            cash=cash if account.available_cash is not None else None,
            holdings=holdings,
            differences=tuple(sorted({b.message for blockers in differences.values() for b in blockers})),
        ), differences

    def unassigned_from_snapshot(self, tx: ReadTx, snapshot: AccountSnapshot) -> Unassigned:
        """
        在尚无滚动推算基准时，在同一事务内依据已采集账户快照与当前单元账本计算未分配资产视图。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param snapshot: 最近保存的实测账户快照。
        :return: 对应的 Unassigned 视图。
        """
        return self._assets(tx, snapshot)[0]

    def replace_unit_differences(self, tx: WriteTx, snapshot: AccountSnapshot) -> None:
        """
        在同一写事务内按已采集账户快照重新计算并替换各交易单元的账本差异阻断，供账户核对模块调用。

        :param tx: 调用方提供的活动写事务句柄。
        :param snapshot: 已校验的实测账户快照。
        """
        _, differences = self._assets(tx, snapshot)
        self.store.replace_unit_differences(tx, differences)

    def latest_cash_sync(self, tx: ReadTx) -> CashSync | None:
        """
        在同一只读或写事务内读取最近一次未分配现金同步记录，供账户资源推算复用。

        :param tx: 调用方提供的活动事务句柄。
        :return: 最近的 CashSync 记录；尚未执行同步时为 None。
        """
        return self.store.latest_cash_sync(tx)

    def account_book(self, tx: ReadTx, day: date) -> tuple[Decimal, dict[Security, AccountHolding]]:
        """
        在同一事务内返回账本现金总额（单元加未分配，元）及按指定北京时间日期区分可卖量的逐股持仓。

        :param tx: 调用方提供的活动事务句柄。
        :param day: 判断批次是否成熟可卖的北京时间日期（买入日早于该日计为可卖）。
        :return: (账本总现金元, 证券到 AccountHolding 的映射)。
        """
        return self.store.account_book(tx, day)

    def cash_shortfall(self, tx: ReadTx, account: AccountSnapshot) -> tuple[Decimal, Decimal] | None:
        """
        检查实测总现金是否少于已归属单元现金合计；存在亏空时返回 (实测总现金, 已归属单元现金合计)。
        """
        if account.available_cash is None or account.frozen_cash is None:
            return None
        measured_total = account.available_cash + account.frozen_cash
        owned_cash = self.store.total_unit_cash(tx)
        return (measured_total, owned_cash) if measured_total < owned_cash else None

    def sync_unassigned_cash(
        self,
        tx: WriteTx,
        account: AccountSnapshot,
        synced_at: datetime,
        *,
        previous_unassigned: Decimal | None = None,
        delta_override: Decimal | None = None,
        record_zero: bool = True,
    ) -> CashSync | None:
        """
        以实测总现金同步未分配现金，不修改任何交易单元现金；实测少于已归属单元现金合计或尚未建基准时返回空。

        :param tx: 调用方核对写事务句柄。
        :param account: 已核验可用与冻结金额的账户快照。
        :param synced_at: 本次同步完成时间。
        :param previous_unassigned: 存在本轮人工成交预同步时传入同步前的未分配现金。
        :param delta_override: 存在本轮人工成交预同步时传入区间现金同步差额。
        :param record_zero: 差额为零时是否写入同步记录；局部现金核对传 False 以避免覆盖未查看的大额差额记录。
        :return: 已完成的现金同步记录；现金亏空、缺失现金证据或未建基准时返回 None。
        """
        if account.available_cash is None or account.frozen_cash is None:
            return None
        current_unassigned = self.store.get_external_cash(tx)
        if current_unassigned is None:
            return None
        measured_total = account.available_cash + account.frozen_cash
        owned_cash = self.store.total_unit_cash(tx)
        if measured_total < owned_cash:
            return None
        new_unassigned = measured_total - owned_cash
        prev = current_unassigned if previous_unassigned is None else previous_unassigned
        delta = (new_unassigned - current_unassigned) if delta_override is None else delta_override
        if new_unassigned != current_unassigned:
            self.store.set_external_cash(tx, new_unassigned)
            bump_resource_revision(tx)
        sync = CashSync(prev, measured_total, new_unassigned, delta, account.account_snapshot_id, synced_at)
        if record_zero or delta != ZERO:
            self.store.record_cash_sync(tx, sync)
        return sync

    def account_totals_match(self, tx: ReadTx, account: AccountSnapshot) -> tuple[bool, set[Security]]:
        """
        核对实测总现金是否覆盖已归属单元现金合计，以及持仓总股数是否与成交账本逐股相等。
        调用方按独立读取状态决定是否使用对应结果；可卖量使用实测值。
        """
        _, holdings = self.account_book(tx, account.received_at.astimezone(BEIJING).date())
        expected = {security: holding.shares for security, holding in holdings.items()}
        actual = {holding.security: holding.shares for holding in account.holdings}
        matches = (
            account.available_cash is not None
            and account.frozen_cash is not None
            and self.cash_shortfall(tx, account) is None
        )
        return matches, {
            security
            for security in expected.keys() | actual.keys()
            if expected.get(security, 0) != actual.get(security, 0)
        }

    def _check_allocation(self, tx: ReadTx, assets: Unassigned, request: Allocation, *, day: date) -> None:
        unit = self.get_unit(tx, request.unit_id)
        if unit.archived or unit.environment != "live":
            raise Rejected(Problem("blocked", "只有未归档的实盘单元可归属账户资产"))
        if not request.cash and not request.lots:
            raise Rejected(Problem("invalid", "归属必须指定现金或批次"))
        active = self.active_reservations(tx)
        # 终端余额和持仓可能先于本地成交回报。未核清卖单收入或同股买入份额，不能作为他人的期初资产。
        requested = {lot.security for lot in request.lots}
        if any((request.cash and r.shares) or (r.cash and r.position.security in requested) for r in active):
            raise Rejected(Problem("blocked", "该资产可能含未入账成交，请先核对在途原单"))
        if request.cash:
            if assets.cash is None:
                raise Rejected(Problem("read_failed", "归属等待有效现金证据"))
            if request.cash > assets.cash:
                raise Rejected(Problem("insufficient_assets", "未分配现金不足"))
        holdings = {h.security: h for h in assets.holdings}
        occupied = {lot.position.security for lot in self.lots(tx, (unit.unit_id,))}
        inflight = {r.position.security for r in active if r.position.unit_id == unit.unit_id}
        shares: Counter[Security] = Counter()
        mature: Counter[Security] = Counter()
        basis_day = assets.snapshot_received_at.astimezone(BEIJING).date()
        for lot in request.lots:
            if (
                market_for(lot.security.code) != lot.security.market
                or lot.amount <= 0
                or lot.fee < 0
                or lot.bought > day
                or self.market.trading_day(lot.bought) != "open"
            ):
                raise Rejected(Problem("invalid", "批次证券、金额、费用或买入日无效"))
            shares[lot.security] += lot.shares
            if lot.bought < basis_day:
                mature[lot.security] += lot.shares
        if inflight.intersection(shares) or len(occupied | inflight | shares.keys()) > unit.config.max_holdings:
            raise Rejected(Problem("blocked", "归属与原单占用或持股名额冲突"))
        for security, q in shares.items():
            h = holdings.get(security)
            if (
                h is None
                or q > h.shares
                or mature[security] > h.sellable_shares
                or q - mature[security] > h.shares - h.sellable_shares
            ):
                raise Rejected(Problem("insufficient_assets", "拟归属批次与未分配持仓或可卖量不符"))

    def get_allocation(self, tx: ReadTx, allocation_id: str) -> AllocationView:
        """
        在调用方事务内读取指定资产归属预览或已确认视图。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param allocation_id: 归属预览稳定身份。
        :return: AllocationView。
        :raises Rejected: 找不到归属预览时抛出 not_found。
        """
        view = self.store.get_allocation(tx, allocation_id)
        if view is None:
            raise Rejected(Problem("not_found", "找不到归属预览"))
        return view

    def preview_allocation_in_tx(
        self,
        tx: WriteTx,
        assets: Unassigned,
        request: Allocation,
        *,
        day: date,
    ) -> AllocationView:
        """
        在调用方写事务内按当前未分配资产校验并保存资产归属预览，不采集外部终端或预占资产。

        :param tx: 调用方提供的活动写事务句柄。
        :param assets: 同一事务内由账户模块计算得到的未分配资产视图。
        :param request: 归属预览请求。
        :param day: 北京时间当日日期。
        :return: 已落盘的 preview 状态 AllocationView。
        """
        self._check_allocation(tx, assets, request, day=day)
        securities = {holding.security: holding.security for holding in assets.holdings}
        allocation = Allocation(
            account_snapshot_id=assets.account_snapshot_id,
            unit_id=request.unit_id,
            cash=request.cash,
            lots=tuple(lot.model_copy(update={"security": securities[lot.security]}) for lot in request.lots),
        )
        result = AllocationView(
            allocation_id=uuid4().hex,
            allocation=allocation,
            snapshot_received_at=assets.snapshot_received_at,
            status="preview",
        )
        self.store.create_allocation_preview(tx, result)
        return result

    def commit_allocation(
        self,
        tx: WriteTx,
        allocation_id: str,
        assets: Unassigned,
        confirmed_snapshot_id: str,
        *,
        day: date,
    ) -> AllocationView:
        """
        在调用方写事务内重验资产归属约束并原子落盘；同一预览已确认时幂等返回。

        :param tx: 调用方提供的活动写事务句柄。
        :param allocation_id: 待确认的归属预览身份。
        :param assets: 当前同一事务内已核对的未分配资产视图。
        :param confirmed_snapshot_id: 确认所依据的账户快照身份。
        :param day: 北京时间当日日期。
        :return: 确认后的 AllocationView。
        """
        view = self.get_allocation(tx, allocation_id)
        if view.status == "confirmed":
            return view
        request = view.allocation
        self._check_allocation(tx, assets, request, day=day)
        unit = self.get_unit(tx, request.unit_id)
        new_external_cash, external_lot_deductions = self._plan_unassigned_consumption(tx, request, day)
        new_lots = tuple(
            Lot(
                uuid4().hex,
                PositionKey(unit.unit_id, lot.security),
                lot.bought,
                lot.shares,
                lot.amount,
                lot.fee,
                None,
            )
            for lot in request.lots
        )
        self.store.apply_allocation_confirmation(
            tx,
            allocation_id=allocation_id,
            confirmed_snapshot_id=confirmed_snapshot_id,
            unit_id=unit.unit_id,
            new_unit_cash=unit.cash + request.cash,
            new_lots=new_lots,
            new_external_cash=new_external_cash,
            external_lot_deductions=external_lot_deductions,
        )
        return self.get_allocation(tx, allocation_id)

    def _plan_unassigned_consumption(
        self, tx: ReadTx, request: Allocation, day: date
    ) -> tuple[Decimal, tuple[ExternalLotDeduction, ...]]:
        external_cash = self.store.get_external_cash(tx)
        if external_cash is None:
            raise Rejected(Problem("read_failed", "归属未确认：缺少已核对的未分配资产账本"))
        remaining_cash = external_cash - request.cash
        if remaining_cash < 0:
            raise Rejected(Problem("insufficient_assets", "未分配现金不足"))
        bucket_cache: dict[tuple[Security, bool], list[tuple[str, int]]] = {}
        deductions: dict[str, int] = {}
        for lot in request.lots:
            key = (lot.security, lot.bought < day)
            if key not in bucket_cache:
                bucket_cache[key] = [
                    (rec.lot_id, rec.shares)
                    for rec in self.store.list_external_lots_for_consumption(tx, lot.security, day, mature=key[1])
                ]
            remaining = lot.shares
            bucket = bucket_cache[key]
            for idx, (lid, available) in enumerate(bucket):
                if available <= 0:
                    continue
                take = min(remaining, available)
                bucket[idx] = (lid, available - take)
                deductions[lid] = deductions.get(lid, 0) + take
                remaining -= take
                if remaining == 0:
                    break
            if remaining:
                raise Rejected(Problem("insufficient_assets", "未分配持仓或可卖量已变化"))
        return remaining_cash, tuple(ExternalLotDeduction(lid, qty) for lid, qty in deductions.items())

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        """
        读取用户明确设置的费用规则；新库尚未设置时不能按零费用规划。
        """
        rule = self.store.get_fee_rule(tx)
        if rule is None:
            raise Rejected(Problem("missing_input", "尚未配置账户费用规则"))
        return rule

    def set_fee_rule(self, rule: FeeRule) -> FeeRule:
        """
        保存后续计划用的账户规则，不改写已有计划或原单。非负约束由 FeeRule 字段在接口边界校验。
        """
        with self.uow.write() as tx:
            self.store.save_fee_rule(tx, rule)
        return rule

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
        在发送方事务中按最新账本重验资产约束，再按本地原单身份预占，不自行提交。
        计划的价格、数量、证券和预估费用已在规划时固定，调用方保证同一计划只预占一次。
        模拟计划须携带当前周期身份并传入空账户，实盘计划须传入真实账户推算资源。
        """
        pos = plan.position
        cash, shares = self._check_submission(tx, plan, account, valuation_prices=valuation_prices)
        reservation = Reservation(uuid4().hex, order_id, pos, cash, shares, "active")
        self.store.create_reservation(tx, reservation, plan)
        return reservation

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
        复查已预占的固定计划。其他原单的占用仍须扣除，本原单占用须与原计划相符。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param order_id: 本地原单身份。
        :param plan: 固定交易计划。
        :param account: 由账户模块在同一事务内推算并已排除本原单自身占用的账户资源。
        :param valuation_prices: 可选持仓估值价格映射；生效总仓位上限低于 100% 且买入时用于校验可增持预算。
        :return: 参与本次复查的账户推算资源。
        """
        cash, shares = self._check_submission(tx, plan, account, order_id=order_id, valuation_prices=valuation_prices)
        reserved = self.store.get_active_reservation_for_plan(tx, order_id, plan.plan_id)
        if reserved is None or reserved != (cash, shares):
            raise Rejected(Problem("blocked", "原单的固定资源预占已变化"))
        return account

    def _check_submission(
        self,
        tx: ReadTx,
        plan: Plan,
        account: AccountResources | None,
        *,
        order_id: str | None = None,
        valuation_prices: Mapping[Security, Decimal] | None = None,
    ) -> tuple[Decimal, int]:
        pos, side = plan.position, plan.side
        key = pos.unit_id
        amount = plan.limit_price * plan.shares
        unit = self.get_unit(tx, key)
        if (account is None) != (unit.environment == "simulated") or plan.cycle_id != unit.cycle_id:
            raise Rejected(Problem("blocked", "计划交易环境或模拟周期与单元不符"))
        if unit.effective_trading_mode == "paused":
            raise Rejected(Problem("blocked", "交易单元当前处于暂停委托模式"))
        if side == "buy" and unit.effective_trading_mode == "reduce_only":
            raise Rejected(Problem("blocked", "交易单元当前处于只减不增模式，禁止买入"))
        blockers = submission_blockers(unit.blockers, side, pos.security)
        if unit.archived or blockers:
            raise Rejected(Problem("blocked", "单元已归档或存在待核对差异"))
        reservations = self.active_reservations(tx) if account is not None else self.reservations(tx, (key,))
        rs = [r for r in reservations if r.status == "active" and r.position.security == pos.security]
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
        holding_positions = self.positions(tx, (key,))
        holding = next((p for p in holding_positions if p.position == pos), None)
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
            other_reserved = max(ZERO, unit.reserved_cash - (own.cash if own else ZERO))
            if min(unit.cash - other_reserved, available_cash) < cash:
                raise Rejected(Problem("insufficient_assets", "单元或账户可用现金不足"))
            if unit.effective_total_position_pct < _ONE:
                metrics = compute_unit_risk_metrics(
                    replace(unit, reserved_cash=other_reserved),
                    holding_positions,
                    valuation_prices or {},
                )
                if metrics.incrementable_budget is None:
                    raise Rejected(Problem("missing_input", MISSING_VALUATION))
                if metrics.incrementable_budget < cash:
                    raise Rejected(
                        Problem(
                            "blocked",
                            f"超过单元生效总仓位上限（可增持预算 {metrics.incrementable_budget} 元，本次需 {cash} 元）",
                        )
                    )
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
