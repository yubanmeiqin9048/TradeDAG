from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from tradedag_sdk.types import (
    BEIJING,
    Clock,
    PositionKey,
    Problem,
    Rejected,
    Security,
    Side,
    is_etf_security,
    market_for,
)

from tradedag.formula.models import PositionContext
from tradedag.kernel.rules import CENT, ZERO, cumulative_fee
from tradedag.kernel.tx import ReadTx, UnitOfWork, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.market.models import MarketData
from tradedag.trading.ledger._sql import ExternalLotDeduction, PortfolioStore
from tradedag.trading.ledger.external import ExternalSettlementMixin
from tradedag.trading.ledger.state import (
    build_allocated_lots,
    check_submission_constraints,
    compute_fill_settlement,
    compute_positions,
    validate_unit_config,
)
from tradedag.trading.models import (
    DEFAULT_SIMULATION_FEE,
    AccountFreeze,
    AccountHolding,
    AccountResources,
    AccountSnapshot,
    ActiveCycleBaseline,
    Allocation,
    AllocationView,
    CashAdjustment,
    CashSync,
    DifferenceCode,
    FeeRule,
    Fill,
    LedgerPosting,
    Plan,
    Position,
    Reservation,
    SimulationCycle,
    TradingEnvironment,
    Unassigned,
    Unit,
    UnitBlocker,
    UnitConfig,
    difference_blocker,
)


def _reservation_overage(reservation: Reservation, freeze: AccountFreeze | None) -> tuple[Decimal, int]:
    if freeze is None:
        return ZERO, 0
    return max(ZERO, reservation.cash - freeze.cash), max(0, reservation.shares - freeze.shares)


class WorkbenchLedger(ExternalSettlementMixin):
    """
    事务化工作台资产账本；将纯核算规则投影到短事务 SQLite 存储中。
    跨模块联动（如模拟重置终结执行委托、删除/归档单元引用检查）由 TradingCoordinator 在同一写事务内编排。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        market: MarketData,
        clock: Clock,
        *,
        store: PortfolioStore | None = None,
    ) -> None:
        self.uow = uow
        self.market = market
        self.clock = clock
        self.store = store or PortfolioStore()

    def reservations(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]:
        """
        返回全部状态供核对；只有 active 仍占用资产。
        """
        return self.store.list_reservations(tx, unit_ids)

    def positions(self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        同单元同股才合并；可卖量为昨日及以前的余量扣除活动卖单预占。

        :param as_of: 可卖量的北京时间日期，默认当天；预览可沿用保存依据的日期。
        """
        today = as_of or self.clock.now().astimezone(BEIJING).date()
        return compute_positions(self.lots(tx, unit_ids), self.reservations(tx, unit_ids), today)

    def day_start_positions(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None
    ) -> dict[PositionKey, int]:
        """
        返回指定单元在目标北京交易日开盘前的日初持仓股数；盘中首笔成交前自动沿用当前持仓，首笔成交后保持冻结基准。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param unit_ids: 待查询的交易单元身份元组；为空表示全部单元。
        :param as_of: 北京时间交易日，默认当前时钟日期。
        :return: PositionKey 到日初持仓股数的映射；未出现在映射中的证券日初持仓为 0。
        """
        today = as_of or self.clock.now().astimezone(BEIJING).date()
        records = self.store.list_units(tx, unit_ids)
        scoped_ids = tuple(r.unit_id for r in records)
        if not scoped_ids:
            return {}
        active_cycles = {r.unit_id: r.cycle_id for r in records}
        snapshots = self.store.list_day_start_positions(tx, scoped_ids, trading_date=today, active_cycles=active_cycles)
        for pos in self.positions(tx, scoped_ids, as_of=today):
            snapshots.setdefault(pos.position, pos.shares)
        return snapshots

    def _resources(self, tx: ReadTx, account: AccountSnapshot) -> tuple[Decimal, dict[Security, int]]:
        freezes = {f.order_id: f for f in account.order_freezes}
        cash = account.available_cash if account.available_cash is not None else ZERO
        shares = {h.security: h.sellable_shares for h in account.holdings}
        for r in self.active_reservations(tx):
            overage_cash, overage_shares = _reservation_overage(r, freezes.get(r.order_id))
            cash -= overage_cash
            security = r.position.security
            shares[security] = shares.get(security, 0) - overage_shares
        return max(ZERO, cash), {s: max(0, q) for s, q in shares.items()}

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: Decimal, security: Security) -> Decimal:
        """
        按原单累计成交金额计算股票或场内 ETF 的累计费用。
        """
        return cumulative_fee(rule, side, amount, security)

    def context(
        self, tx: ReadTx, position: PositionKey, as_of: date, last: Decimal | None, *, need_held_days: bool = True
    ) -> PositionContext:
        """
        剩余含费成本和最早剩余批次对应的交易日数；无当前价时不伪造收益率。
        """
        lots = [lot for lot in self.lots(tx, (position.unit_id,)) if lot.position == position]
        if not lots:
            raise Rejected(Problem("missing_input", "单元没有此证券的剩余批次", subject=position))
        if any(lot.trading_date > as_of for lot in lots) or (last is not None and (not last.is_finite() or last <= 0)):
            raise Rejected(Problem("invalid", "持仓判定日或当前价格无效", subject=position))
        cost = sum((lot.remaining_amount + lot.remaining_fee for lot in lots), ZERO) / sum(
            lot.remaining_shares for lot in lots
        )
        bought = lots[0].trading_date
        return PositionContext(
            position,
            cost,
            bought,
            self.market.held_days(bought, as_of) if need_held_days else None,
            (last / cost - 1) if last is not None else None,
        )

    def apply_fill(self, tx: WriteTx, plan: Plan, fill: Fill, previous_shares: int, previous_amount: Decimal) -> None:
        """
        在去重与原单进度的同一事务内按确认成交核算。费用取累计差额，不能按单笔重收最低佣金。

        :param tx: 调用方提供的活动写事务句柄。
        :param plan: 固定交易计划（含锁定费用规则与限价）。
        :param fill: 已通过去重与校验的成交明细。
        :param previous_shares: 本笔之前原单已入账的累计成交股数，来自执行方原单进度。
        :param previous_amount: 本笔之前原单已入账的累计成交金额（元）。
        """
        pos = plan.position
        if plan.cycle_id is not None and not self.store.current_simulation_order(tx, fill.order_id, plan):
            raise Rejected(Problem("blocked", "模拟成交不属于当前周期的活动委托"))
        unit_lots = self.lots(tx, (pos.unit_id,))
        pre_fill_shares = sum(lot.remaining_shares for lot in unit_lots if lot.position == pos)
        self.store.ensure_day_start_position(
            tx,
            unit_id=pos.unit_id,
            cycle_id=plan.cycle_id,
            trading_date=fill.trading_date,
            security=pos.security,
            shares=pre_fill_shares,
        )
        settlement = compute_fill_settlement(
            plan=plan,
            fill=fill,
            previous_shares=previous_shares,
            previous_amount=previous_amount,
            unit_cash=self.store.get_unit_cash(tx, pos.unit_id),
            unit_lots=unit_lots,
            allow_same_day_etf=plan.environment == "live",
        )
        self.store.record_fill_settlement(
            tx,
            unit_id=settlement.unit_id,
            unit_cash=settlement.unit_cash,
            fill=fill,
            fee=settlement.fee,
            cost_removed=settlement.cost_removed,
            new_lot=settlement.new_lot,
            lot_consumptions=settlement.lot_consumptions,
            reserved_cash=settlement.reserved_cash,
            reserved_shares=settlement.reserved_shares,
            reservation_status=settlement.reservation_status,
        )

    def release_remainder(self, tx: WriteTx, order_id: str) -> None:
        """
        调用方已证实终结才释放未成交余量；不撤回任何已发生的收支或批次。

        :param tx: 调用方提供的活动写事务句柄。
        :param order_id: 待释放余量的本地原单身份。
        :raises Rejected: 找不到对应原单预占时抛出。
        """
        if not self.store.release_reservation(tx, order_id):
            raise Rejected(Problem("not_found", "找不到原单预占"))

    def units(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, environment: TradingEnvironment | None = None
    ) -> tuple[Unit, ...]:
        """
        按稳定顺序返回单元；空筛选表示账户内全部单元，可按交易环境过滤。
        """
        records = self.store.list_units(tx, unit_ids, environment=environment)
        if not records:
            return ()
        scoped_ids = tuple(record.unit_id for record in records) if environment is not None else unit_ids
        holdings: defaultdict[str, set[Security]] = defaultdict(set)
        reserved: defaultdict[str, Decimal] = defaultdict(lambda: ZERO)
        blockers = self.store.list_unit_differences(tx)
        for lot in self.lots(tx, scoped_ids):
            holdings[lot.position.unit_id].add(lot.position.security)
        for r in self.store.list_active_unit_reservations(tx, scoped_ids):
            if r.cash:
                holdings[r.position.unit_id].add(r.position.security)
                reserved[r.position.unit_id] += r.cash
        today = self.clock.now().astimezone(BEIJING).date()
        result: list[Unit] = []
        for record in records:
            if record.daily_limit_date is not None and record.daily_limit_date < today:
                daily_pct: Decimal | None = None
                daily_date: date | None = None
            else:
                daily_pct = record.daily_position_limit_pct
                daily_date = record.daily_limit_date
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
                    record.submission_paused,
                    daily_position_limit_pct=daily_pct,
                    daily_limit_date=daily_date,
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
        self,
        config: UnitConfig,
        *,
        environment: TradingEnvironment = "live",
        initial_cash: Decimal | None = None,
        fee_rule: FeeRule | None = None,
    ) -> Unit:
        """
        实盘从零资产开始，虚拟单元从指定资金和空仓开始；仅虚拟单元可指定初始独立费用规则。
        """
        with self.uow.write() as tx:
            return self._create_unit(tx, config, environment, initial_cash, fee_rule)

    def copy_unit(self, unit_id: str, name: str, environment: TradingEnvironment, initial_cash: Decimal | None) -> Unit:
        """
        仅复制配置，虚拟单元间复制时同时带入独立费用规则。
        """
        with self.uow.write() as tx:
            source = self.get_unit(tx, unit_id)
            return self._create_unit(
                tx,
                replace(source.config, name=name),
                environment,
                initial_cash,
                source.fee_rule if environment == "simulated" else None,
            )

    def _create_unit(
        self,
        tx: WriteTx,
        config: UnitConfig,
        environment: TradingEnvironment,
        initial_cash: Decimal | None,
        fee_rule: FeeRule | None = None,
    ) -> Unit:
        validate_unit_config(config)
        cash = ZERO
        rule = None
        if environment == "simulated":
            rule = fee_rule or self.store.get_fee_rule(tx) or DEFAULT_SIMULATION_FEE
            cash = initial_cash if initial_cash is not None else Decimal(1_000_000)
        else:
            if initial_cash is not None:
                raise Rejected(Problem("invalid", "实盘资金须从已核对的未分配现金归属"))
            if fee_rule is not None:
                raise Rejected(Problem("invalid", "实盘单元统一使用账户费用规则，不可指定独立费用规则"))
        uid = uuid4().hex
        self.store.create_unit(tx, uid, config, environment=environment, cash=cash, fee_rule=rule)
        if environment == "simulated":
            self.store.start_cycle(tx, uid, uuid4().hex, self.clock.now(), cash)
        return self.get_unit(tx, uid)

    def require_active_simulation(self, tx: ReadTx, unit_id: str, cycle_id: str | None = None) -> Unit:
        """
        校验目标单元为未归档的虚拟单元且周期身份一致。
        """
        unit = self.get_unit(tx, unit_id)
        if unit.environment != "simulated" or unit.archived:
            raise Rejected(Problem("blocked", "此操作仅适用于未归档的虚拟交易单元"))
        if cycle_id is not None and cycle_id != unit.cycle_id:
            raise Rejected(Problem("blocked", "模拟周期已变更，请刷新后重试"))
        return unit

    def reset_simulation_cycle_in_tx(
        self,
        tx: WriteTx,
        unit_id: str,
        cycle_id: str,
        initial_cash: Decimal,
        *,
        at: datetime | None = None,
    ) -> Unit:
        """
        在调用方写事务内释放本单元活动预占、结束旧模拟周期并开启空仓且暂停提交的新周期。
        """
        unit = self.require_active_simulation(tx, unit_id, cycle_id)
        now = at or self.clock.now()
        for reservation in self.reservations(tx, (unit_id,)):
            if reservation.status == "active":
                self.release_remainder(tx, reservation.order_id)
        self.store.end_cycle(tx, cycle_id, now, unit.cash)
        self.store.update_daily_position_limit(tx, unit_id, None, None)
        self.store.start_cycle(tx, unit_id, uuid4().hex, now, initial_cash, paused=True)
        return self.get_unit(tx, unit_id)

    def reset_simulation(self, unit_id: str, cycle_id: str, initial_cash: Decimal) -> Unit:
        """
        单模块重置模拟单元周期；涉及执行侧在途委托终结时请通过 TradingCoordinator.reset_simulation_cycle 编排。
        """
        with self.uow.write() as tx:
            return self.reset_simulation_cycle_in_tx(tx, unit_id, cycle_id, initial_cash)

    def resume_simulation(self, unit_id: str, cycle_id: str) -> Unit:
        """
        仅允许显式恢复当前周期的提交。
        """
        with self.uow.write() as tx:
            self.require_active_simulation(tx, unit_id, cycle_id)
            self.store.resume_cycle(tx, cycle_id)
            return self.get_unit(tx, unit_id)

    def adjust_cash(self, unit_id: str, cycle_id: str, amount: Decimal) -> Unit:
        """
        只对当前周期调整资金，负数不得超过未预占余额。
        """
        if not amount.is_finite() or not amount or amount % CENT:
            raise Rejected(Problem("invalid", "调整金额须非零且精确到分"))
        with self.uow.write() as tx:
            unit = self.require_active_simulation(tx, unit_id, cycle_id)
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
            self.require_active_simulation(tx, unit_id)
            self.store.update_unit_fee(tx, unit_id, rule)
            return self.get_unit(tx, unit_id)

    def edit_unit(self, unit_id: str, config: UnitConfig) -> Unit:
        """
        仅更新配置；新上限不能小于已占用的持股名额。
        """
        validate_unit_config(config)
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            if unit.archived or config.max_holdings < unit.occupied_holding_quota:
                raise Rejected(Problem("blocked", "单元已归档或名额小于已有占用"))
            self.store.update_unit_config(tx, unit_id, config)
            return self.get_unit(tx, unit_id)

    def set_daily_position_limit_in_tx(
        self,
        tx: WriteTx,
        unit_id: str,
        position_limit_pct: Decimal,
        *,
        effective_date: date,
    ) -> Unit:
        """
        在调用方写事务内设置单元指定北京交易日的临时总仓位比例上限。
        """
        if not position_limit_pct.is_finite() or position_limit_pct < ZERO or position_limit_pct > Decimal(1):
            raise Rejected(Problem("invalid", "单元总仓位上限须在 0% 到 100% 之间"))
        unit = self.get_unit(tx, unit_id)
        if unit.archived:
            raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限"))
        self.store.update_daily_position_limit(tx, unit_id, position_limit_pct, effective_date)
        return self.get_unit(tx, unit_id)

    def set_daily_position_limit(
        self,
        unit_id: str,
        position_limit_pct: Decimal,
        *,
        effective_date: date,
    ) -> Unit:
        """
        设置单元指定北京交易日的临时总仓位比例上限。
        """
        with self.uow.write() as tx:
            return self.set_daily_position_limit_in_tx(tx, unit_id, position_limit_pct, effective_date=effective_date)

    def clear_daily_position_limit_in_tx(self, tx: WriteTx, unit_id: str) -> Unit:
        """
        在调用方写事务内清除单元的单交易日临时总仓位覆盖，恢复为持久基准上限。
        """
        unit = self.get_unit(tx, unit_id)
        if unit.archived:
            raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限"))
        self.store.update_daily_position_limit(tx, unit_id, None, None)
        return self.get_unit(tx, unit_id)

    def clear_daily_position_limit(self, unit_id: str) -> Unit:
        """
        清除单元的单交易日临时总仓位覆盖，恢复为持久基准上限。
        """
        with self.uow.write() as tx:
            return self.clear_daily_position_limit_in_tx(tx, unit_id)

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
        """
        在调用方写事务内按目标比例、生效范围与更新模式调整单元总仓位上限，返回 (原生效比例, 新生效比例, 是否产生变更)。
        """
        if not target_pct.is_finite() or target_pct < ZERO or target_pct > Decimal(1):
            raise Rejected(Problem("invalid", "单元总仓位上限须在 0% 到 100% 之间"))
        unit = self.get_unit(tx, unit_id)
        if unit.archived:
            raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限"))
        prev = unit.effective_position_limit_pct(trading_date)
        has_daily_for_date = unit.daily_position_limit_pct is not None and unit.daily_limit_date == trading_date
        if duration == "today":
            new_daily = target_pct if operation == "set" else min(prev, target_pct)
            if operation == "lower_only" and new_daily >= prev and not has_daily_for_date:
                return prev, prev, False
            changed = unit.daily_position_limit_pct != new_daily or unit.daily_limit_date != trading_date
            if changed:
                self.store.update_daily_position_limit(tx, unit_id, new_daily, trading_date)
            return prev, new_daily, changed
        old_base = unit.config.base_position_limit_pct
        if operation == "set":
            changed = (
                target_pct != old_base or unit.daily_position_limit_pct is not None or unit.daily_limit_date is not None
            )
            if target_pct != old_base:
                self.store.update_unit_config(tx, unit_id, replace(unit.config, base_position_limit_pct=target_pct))
            self.store.update_daily_position_limit(tx, unit_id, None, None)
            return prev, target_pct, changed
        new_base = min(old_base, target_pct)
        base_changed = new_base != old_base
        if base_changed:
            self.store.update_unit_config(tx, unit_id, replace(unit.config, base_position_limit_pct=new_base))
        daily_changed = False
        if has_daily_for_date:
            assert unit.daily_position_limit_pct is not None
            new_daily = min(unit.daily_position_limit_pct, target_pct)
            daily_changed = new_daily != unit.daily_position_limit_pct
            if daily_changed:
                self.store.update_daily_position_limit(tx, unit_id, new_daily, trading_date)
            new_effective = new_daily
        else:
            new_effective = new_base
        return prev, new_effective, base_changed or daily_changed

    def _unit_removal_blockers(self, tx: ReadTx, unit: Unit, *, external_references: Sequence[str] = ()) -> list[str]:
        reasons = [b.message for b in unit.blockers]
        if unit.environment == "live" and (unit.cash or unit.occupied_holding_quota or unit.reserved_cash):
            reasons.append("仍有资产或原单占用")
        if unit.environment == "simulated" and any(
            r.status == "active" for r in self.reservations(tx, (unit.unit_id,))
        ):
            reasons.append("仍有模拟原单占用")
        reasons.extend(external_references)
        return reasons

    def archive_unit_in_tx(self, tx: WriteTx, unit_id: str, *, external_references: Sequence[str] = ()) -> Unit:
        """
        在调用方写事务内核对资产、未决占用与外部引用后归档交易单元，不删除历史。
        """
        unit = self.get_unit(tx, unit_id)
        reasons = self._unit_removal_blockers(tx, unit, external_references=external_references)
        if reasons:
            raise Rejected(Problem("blocked", "不能归档：" + "；".join(reasons)))
        self.store.archive_unit(tx, unit_id)
        return self.get_unit(tx, unit_id)

    def archive_unit(self, unit_id: str) -> Unit:
        """
        单模块归档交易单元；涉及工作流或执行侧引用核查时请通过 TradingCoordinator.archive_unit 编排。
        """
        with self.uow.write() as tx:
            return self.archive_unit_in_tx(tx, unit_id)

    def delete_unit_in_tx(self, tx: WriteTx, unit_id: str, *, external_references: Sequence[str] = ()) -> None:
        """
        在调用方写事务内核对资产、历史记账、预占与外部引用后删除空交易单元。
        """
        unit = self.get_unit(tx, unit_id)
        reasons = self._unit_removal_blockers(tx, unit, external_references=external_references)
        if self.lots(tx, (unit_id,)) or self.reservations(tx, (unit_id,)) or self.ledger_postings_in_tx(tx, (unit_id,)):
            reasons.append("单元已有历史批次、预占或成交记账，仅可归档")
        if reasons:
            raise Rejected(Problem("blocked", "不能删除：" + "；".join(reasons)))
        self.store.delete_unit(tx, unit_id)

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
            self.store.bump_resource_revision(tx)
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
            self.store.bump_resource_revision(tx)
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
        after_basis: Counter[Security] = Counter()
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
            elif lot.bought > basis_day:
                after_basis[lot.security] += lot.shares
        if inflight.intersection(shares) or len(occupied | inflight | shares.keys()) > unit.config.max_holdings:
            raise Rejected(Problem("blocked", "归属与原单占用或持股名额冲突"))
        for security, q in shares.items():
            h = holdings.get(security)
            unsellable = after_basis[security] if is_etf_security(security) else q - mature[security]
            if (
                h is None
                or q > h.shares
                or mature[security] > h.sellable_shares
                or unsellable > h.shares - h.sellable_shares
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
        new_lots = build_allocated_lots(unit.unit_id, assets, request)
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

        def draw(security: Security, mature: bool, needed: int) -> int:
            key = (security, mature)
            if key not in bucket_cache:
                bucket_cache[key] = [
                    (rec.lot_id, rec.shares)
                    for rec in self.store.list_external_lots_for_consumption(tx, security, day, mature=mature)
                ]
            bucket = bucket_cache[key]
            remaining = needed
            for idx, (lid, available) in enumerate(bucket):
                if available <= 0:
                    continue
                take = min(remaining, available)
                bucket[idx] = (lid, available - take)
                deductions[lid] = deductions.get(lid, 0) + take
                remaining -= take
                if remaining == 0:
                    break
            return remaining

        for lot in request.lots:
            mature_bucket = lot.bought < day
            remaining = draw(lot.security, mature_bucket, lot.shares)
            if remaining and not mature_bucket and lot.bought == day and is_etf_security(lot.security):
                remaining = draw(lot.security, True, remaining)
            if remaining:
                raise Rejected(Problem("insufficient_assets", "未分配持仓或可卖量已变化"))
        return remaining_cash, tuple(ExternalLotDeduction(lid, qty) for lid, qty in deductions.items())

    def saved_fee_rule(self, tx: ReadTx) -> FeeRule | None:
        """
        读取已保存的账户费用规则，尚未配置时返回 None。
        """
        return self.store.get_fee_rule(tx)

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        """
        读取用户明确设置的费用规则；新库尚未设置时不能按零费用规划。
        """
        rule = self.saved_fee_rule(tx)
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

    def reserve(self, tx: WriteTx, order_id: str, plan: Plan, account: AccountResources | None) -> Reservation:
        """
        在发送方事务中按最新账本重验资产约束，再按本地原单身份预占，不自行提交。
        计划的价格、数量、证券和预估费用已在规划时固定，调用方保证同一计划只预占一次。
        模拟计划须携带当前周期身份并传入空账户，实盘计划须传入真实账户推算资源。
        """
        pos = plan.position
        cash, shares = self._check_submission(tx, plan, account)
        reservation = Reservation(uuid4().hex, order_id, pos, cash, shares, "active")
        self.store.create_reservation(tx, reservation, plan)
        return reservation

    def check_reserved_submission(
        self,
        tx: ReadTx,
        order_id: str,
        plan: Plan,
        account: AccountResources,
    ) -> AccountResources:
        """
        复查已预占的固定计划。其他原单的占用仍须扣除，本原单占用须与原计划相符。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param order_id: 本地原单身份。
        :param plan: 固定交易计划。
        :param account: 由账户模块在同一事务内推算并已排除本原单自身占用的账户资源。
        :return: 参与本次复查的账户推算资源。
        """
        cash, shares = self._check_submission(tx, plan, account, order_id=order_id)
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
    ) -> tuple[Decimal, int]:
        pos = plan.position
        key = pos.unit_id
        unit = self.get_unit(tx, key)
        reservations = self.active_reservations(tx) if account is not None else self.reservations(tx, (key,))
        holding = next((p for p in self.positions(tx, (key,)) if p.position == pos), None)
        return check_submission_constraints(
            unit=unit,
            plan=plan,
            account=account,
            scoped_reservations=reservations,
            holding=holding,
            order_id=order_id,
        )


__all__ = [
    "DEFAULT_SIMULATION_FEE",
    "WorkbenchLedger",
]
