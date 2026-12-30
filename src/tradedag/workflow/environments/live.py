from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from threading import Event, Lock
from typing import Any, Literal

from tradedag_sdk.types import BEIJING, Clock, PositionKey, Problem, Rejected, Side

from tradedag.advice import AdviceResult, AdviceRouter, AdviceService
from tradedag.formula.models import Formulas, FormulaSnapshot, PositionContext
from tradedag.kernel import ReadTx, UnitOfWork, WriteTx
from tradedag.market import MarketData, MarketRouter
from tradedag.platform.db import SQLiteError
from tradedag.platform.logging import logger
from tradedag.sources import SourceResult, Sources, SourcesRouter
from tradedag.trading.models import (
    Batch,
    Execution,
    FillRecord,
    Intent,
    Ledger,
    OpenOrderSnapshot,
    Order,
    OrderEventFacts,
    Position,
    SubmissionPermissions,
    Unit,
)
from tradedag.watchlist import (
    WatchlistDiff,
    WatchlistMember,
    WatchlistService,
    WatchlistSkippedMember,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
    WatchlistWriteOrigin,
)

from .._sql import PortMemberBatch, WorkflowStore
from ..condition_history import RouteGatingInput, apply_route_gating, rule_is_stateful
from ..engine import RoundInterrupted, WorkflowEngine, sync_ports
from ..graph import Step
from ..models import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelActionOutcome,
    EntryEvent,
    NodeResult,
    OrderScope,
    PositionLimitActionRecord,
    PositionLimitDuration,
    PositionLimitOperation,
    PositionsNode,
    ResultStatus,
    RouteNode,
    Run,
    SourceNode,
    WatchlistEventFacts,
)
from ..nodes import PortDelivery, collapse_by_security, identity

_DEFERRED_CONTROL_REJECTIONS = frozenset({"unauthorized", "paused", "expired"})


def _database_busy(exc: Exception) -> bool:
    return isinstance(exc, SQLiteError) and (getattr(exc, "sqlite_errorcode", 0) & 255) in (5, 6)


class PinnedServiceView:
    """
    为单次工作流轮次、试运行或试算固定选股来源与行情服务实例的服务视图。
    """

    def __init__(self, target: Any, *, sources: Any, market: Any) -> None:
        self._target = target
        self.sources = sources
        self.market = market

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


def _preview_effective_position_limit(
    unit: Unit,
    *,
    target_pct: Decimal,
    duration: PositionLimitDuration,
    operation: PositionLimitOperation,
    trading_date: date,
) -> tuple[Decimal, Decimal]:
    prev = unit.effective_position_limit_pct(trading_date)
    if duration == "today":
        applied = target_pct if operation == "set" else min(prev, target_pct)
        return prev, applied
    if operation == "set":
        return prev, target_pct
    has_daily_for_date = unit.daily_position_limit_pct is not None and unit.daily_limit_date == trading_date
    if has_daily_for_date:
        assert unit.daily_position_limit_pct is not None
        return prev, min(unit.daily_position_limit_pct, target_pct)
    return prev, min(unit.config.base_position_limit_pct, target_pct)


def pin_providers(sources: Any, market: Any, advice: Any = None) -> tuple[Any, Any, Any, Callable[[], None]]:
    """
    若来源、行情或仓位建议对象为路由器实例，固定当前代次实例并返回幂等释放回调。
    """
    with sources.switch_lock if isinstance(sources, SourcesRouter) else nullcontext():
        sources_lease = sources.pin() if isinstance(sources, SourcesRouter) else None
        pinned_sources = sources_lease.value if sources_lease is not None else sources
        try:
            market_lease = market.pin() if isinstance(market, MarketRouter) else None
        except BaseException:
            if sources_lease is not None:
                sources_lease.release()
            raise
        try:
            advice_lease = advice.pin() if isinstance(advice, AdviceRouter) else None
        except BaseException:
            if market_lease is not None:
                market_lease.release()
            if sources_lease is not None:
                sources_lease.release()
            raise
    pinned_market = market_lease.value if market_lease is not None else market
    pinned_advice = advice_lease.value if advice_lease is not None else advice
    released = False
    lock = Lock()

    def release() -> None:
        nonlocal released
        with lock:
            if released:
                return
            released = True
        if advice_lease is not None:
            advice_lease.release()
        if market_lease is not None:
            market_lease.release()
        if sources_lease is not None:
            sources_lease.release()

    return pinned_sources, pinned_market, pinned_advice, release


class LiveRoundEnv:
    """
    实盘轮次执行环境，实现 RoundEnvironment 协议并将节点进度、出口交付与条件历史原子写入 SQLite。
    """

    cancel_stamp_source: str = "execution.cancel"
    check_trade_deadline_before_plan: bool = True
    use_round_plans: bool = True

    def __init__(
        self,
        *,
        uow: UnitOfWork,
        store: WorkflowStore,
        sources: Sources,
        market: MarketData,
        formulas: Formulas,
        ledger: Ledger,
        execution: Execution,
        clock: Clock,
        watchlists: WatchlistService | None,
        run: Run,
        stop: Event,
        wake: Event,
        event: EntryEvent | None,
        require_planning: Callable[[ReadTx, str, str, datetime], SubmissionPermissions],
        on_end: Callable[
            [WriteTx, Run, Literal["interrupted", "timed_out", "failed", "succeeded", "partial"], Problem | None],
            None,
        ],
        cancel_order_fn: Callable[[str, str], Order] | None = None,
        advice: AdviceService | AdviceRouter | None = None,
    ) -> None:
        self._uow = uow
        self._store = store
        self.sources = sources
        self.market = market
        self.advice = advice
        self.formulas = formulas
        self._ledger = ledger
        self._execution = execution
        self.clock = clock
        self._watchlists = watchlists
        self.run = run
        self.stop = stop
        self.wake = wake
        self.event = event
        self._require_planning = require_planning
        self._on_end = on_end
        self._cancel_order_fn = cancel_order_fn
        self.workflow_id = run.workflow_id
        self.run_id = run.run_id
        self.entry_id = run.entry_id
        self.result_seconds = run.result_seconds
        self.plan_seconds = run.plan_seconds
        self.deadline = run.deadline
        self.trading_day_date = run.started_at.astimezone(BEIJING).date()

    def check_interrupt(self) -> None:
        """
        检查本轮是否收到中断信号，已中断时立即抛出 RoundInterrupted。
        """
        if self.stop.is_set():
            raise RoundInterrupted

    def require_open_trading_day(self, day: date) -> None:
        """
        校验指定日期为可交易日，无法确认或休市时拒绝节点执行。
        """
        trading = self.market.trading_day(day)
        if trading != "open":
            raise Rejected(
                Problem(
                    "read_failed" if trading == "unknown" else "blocked",
                    "无法确认本次交易日" if trading == "unknown" else "今日不是交易日",
                )
            )

    def event_payload(self) -> tuple[str | None, WatchlistEventFacts | None, OrderEventFacts | None]:
        """
        返回本轮事件入口的触发事件标识与股票池/委托事件载荷。
        """
        if self.event is None:
            return None, None, None
        return self.event.event_id, self.event.watchlist_event, self.event.order_event

    def read_position_context(
        self, pos_key: PositionKey, day: date, last: Decimal | None, *, need_held_days: bool
    ) -> PositionContext:
        """
        在短只读事务内读取指定持仓在目标日期的账本上下文。
        """
        with self._uow.read() as tx:
            return self._ledger.context(tx, pos_key, day, last, need_held_days=need_held_days)

    def read_unit_positions(self, unit_id: str, *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        在短只读事务内读取指定交易单元的全部持仓。
        """
        with self._uow.read() as tx:
            return self._ledger.positions(tx, (unit_id,))

    def read_unit(self, unit_id: str) -> Unit | None:
        """
        在短只读事务内读取单个交易单元快照。
        """
        with self._uow.read() as tx:
            found = self._ledger.units(tx, (unit_id,))
            return found[0] if found else None

    def read_unit_day_start(self, unit_id: str, *, as_of: date) -> dict[PositionKey, int]:
        """
        在短只读事务内读取交易单元在指定交易日的日初持仓股数。
        """
        with self._uow.read() as tx:
            return self._ledger.day_start_positions(tx, (unit_id,), as_of=as_of)

    def read_unit_trade_fills(self, unit: Unit) -> tuple[FillRecord, ...]:
        """
        在短只读事务内读取交易单元当前周期内的全部成交明细。
        """
        with self._uow.read() as tx:
            fee_reader = getattr(self._ledger, "fill_fees_in_tx", None)
            fee_by_fill = fee_reader(tx) if callable(fee_reader) else {}
            list_fills = getattr(self._execution, "list_fill_records_in_tx", None)
            if callable(list_fills):
                return tuple(
                    list_fills(
                        tx,
                        fee_by_fill=fee_by_fill,
                        environment=unit.environment,
                        unit_id=unit.unit_id,
                        cycle_id=unit.cycle_id,
                    )
                )
            return ()

    def read_unit_open_orders(self, unit: Unit) -> tuple[OpenOrderSnapshot, ...]:
        """
        在短只读事务内读取指定交易单元当前周期的全部活动委托快照。
        """
        with self._uow.read() as tx:
            return self._execution.open_orders_in_tx(
                tx,
                unit_ids=(unit.unit_id,),
                active_cycles={unit.unit_id: unit.cycle_id},
            )

    def read_source_candidates(self, plugin_id: str, strategy_id: str, day: date, deadline: datetime) -> SourceResult:
        """
        从已固定的选股来源服务读取指定策略在交易日的候选股票集。
        """
        return self.sources.candidates(plugin_id, strategy_id, day, deadline)

    def read_position_advice(self, day: date, deadline: datetime) -> AdviceResult:
        """
        从已固定的仓位建议服务读取指定交易日的正式外部建议仓位。
        """
        if self.advice is None:
            raise Rejected(Problem("missing_input", "未选用仓位建议插件"))
        return self.advice.read(day, deadline)

    def read_watchlist_members(self, watchlist_id: str, *, now: datetime) -> tuple[WatchlistMember, ...]:
        """
        读取目标股票池当前有效成员列表。
        """
        if self._watchlists is None:
            raise Rejected(Problem("unsupported", "当前工作台未装配股票池服务"))
        _, members = self._watchlists.read_members(watchlist_id, now=now)
        return members

    def read_positions_for_units(self, unit_ids: tuple[str, ...], *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        在短只读事务内读取指定交易单元列表的全部持仓记录。
        """
        with self._uow.read() as tx:
            return self._ledger.positions(tx, unit_ids)

    def read_units(self, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        """
        在短只读事务内读取指定交易单元列表的单元定义。
        """
        with self._uow.read() as tx:
            return self._ledger.units(tx, unit_ids)

    def list_open_orders(
        self, unit_ids: tuple[str, ...], *, workflow_id: str | None, side: Side | None
    ) -> tuple[OpenOrderSnapshot, ...]:
        """
        在短只读事务内读取符合单元、工作流与买卖方向过滤条件的在途委托。
        """
        with self._uow.read() as tx:
            units = self._ledger.units(tx, unit_ids)
            active_cycles = {u.unit_id: u.cycle_id for u in units}
            return self._execution.open_orders_in_tx(
                tx,
                unit_ids=tuple(u.unit_id for u in units),
                workflow_id=workflow_id,
                side=side,
                active_cycles=active_cycles,
            )

    def write_watchlist(
        self,
        node_id: str,
        watchlist_id: str,
        operation: WatchlistWriteOperation,
        entries: Sequence[WatchlistWriteEntry],
        *,
        update_existing: bool,
        skipped: Sequence[WatchlistSkippedMember],
        now: datetime,
        deadline: datetime,
    ) -> tuple[WatchlistDiff, str]:
        """
        执行正式股票池写入并返回结构化变更差异与输入依据来源标识。
        """
        if self._watchlists is None:
            raise Rejected(Problem("unsupported", "当前工作台未装配股票池服务", node_id=node_id))
        origin = WatchlistWriteOrigin(
            workflow_id=self.run.workflow_id,
            entry_id=self.run.entry_id,
            node_id=node_id,
            run_id=self.run.run_id,
            chain_id=self.run.chain_id or f"run:{self.run.run_id}",
            chain_path=self.run.chain_path or (f"{self.run.workflow_id}:{self.run.entry_id}",),
        )
        diff = self._watchlists.write_from_workflow(
            watchlist_id,
            operation,
            entries,
            update_existing=update_existing,
            skipped=skipped,
            now=now,
            deadline=deadline,
            origin=origin,
        )
        return diff, f"watchlist:{watchlist_id}"

    def prepare_cancel_permissions(self, node_id: str, now: datetime) -> SubmissionPermissions | None:
        """
        在撤单前重验轮次活动状态与提交规划许可。
        """
        with self._uow.read() as tx:
            if not self._store.is_run_active(tx, self.run.run_id):
                raise RoundInterrupted
            perms = self._require_planning(tx, self.run.workflow_id, self.run.run_id, now)
        if self.stop.is_set():
            raise RoundInterrupted
        return perms

    def cancel_order(
        self,
        node_id: str,
        scope: OrderScope,
        order: OpenOrderSnapshot,
        *,
        perms: SubmissionPermissions | None,
        now: datetime,
        wait_seconds: float,
    ) -> tuple[CancelActionOutcome, str | None]:
        """
        按环境授权与原单撤单状态执行或预览单笔在途委托撤单。
        """
        if perms is not None and not perms.allows(order.environment):
            return "preview", "目标环境交易许可关闭，仅供预览"
        if order.cancel_state in ("requested", "unknown", "confirmed"):
            return "already_requested", "原单已申请撤单或等待确认"
        cancel_key = f"wf-cancel:{self.run.run_id}:{node_id}:{order.order_id}"
        cancel_fn = self._cancel_order_fn or self._execution.cancel_order
        try:
            updated_order = cancel_fn(order.order_id, cancel_key)
        except Rejected as exc:
            return "rejected", exc.problem.message
        if updated_order.cancel_state == "confirmed":
            return "confirmed", None
        if updated_order.cancel_state == "requested":
            return "requested", None
        if updated_order.cancel_state == "rejected":
            return "rejected", "终端拒绝撤单"
        return "unknown", "撤单结果未知，继续核对"

    def apply_position_limit(
        self,
        node_id: str,
        unit_id: str,
        *,
        target_pct: Decimal,
        duration: PositionLimitDuration,
        operation: PositionLimitOperation,
        trading_date: date,
        now: datetime,
    ) -> PositionLimitActionRecord:
        """
        按触发入口对应目标单元环境的交易许可落盘或预览总仓位上限调整，无需人工确认。
        """
        with self._uow.write() as tx:
            if self.stop.is_set() or not self._store.is_run_active(tx, self.run.run_id):
                raise RoundInterrupted
            perms = self._require_planning(tx, self.run.workflow_id, self.run.run_id, now)
            found = self._ledger.units(tx, (unit_id,))
            if not found:
                raise Rejected(Problem("not_found", f"交易单元 {unit_id} 不存在", node_id=node_id))
            unit = found[0]
            if unit.archived:
                raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限", node_id=node_id))
            if not perms.allows(unit.environment):
                env_name = "实盘" if unit.environment == "live" else "模拟"
                prev, applied = _preview_effective_position_limit(
                    unit,
                    target_pct=target_pct,
                    duration=duration,
                    operation=operation,
                    trading_date=trading_date,
                )
                return PositionLimitActionRecord(
                    unit_id=unit.unit_id,
                    environment=unit.environment,
                    duration=duration,
                    operation=operation,
                    previous_effective_pct=prev,
                    target_pct=target_pct,
                    applied_effective_pct=applied,
                    outcome="preview",
                    reason=f"未获{env_name}交易许可，仅供预览",
                )
            prev, applied, changed = self._ledger.apply_position_limit_action_in_tx(
                tx,
                unit_id,
                target_pct=target_pct,
                duration=duration,
                operation=operation,
                trading_date=trading_date,
            )
            return PositionLimitActionRecord(
                unit_id=unit.unit_id,
                environment=unit.environment,
                duration=duration,
                operation=operation,
                previous_effective_pct=prev,
                target_pct=target_pct,
                applied_effective_pct=applied,
                outcome="applied" if changed else "unchanged",
                reason=None,
            )

    def classify_rejected(self, step: Step, exc: Rejected) -> ResultStatus:
        """
        将节点执行期间捕获的业务拒绝映射为实盘节点终态。
        """
        code = exc.problem.code
        if code == "expired":
            return "expired"
        if code == "timeout":
            return "timed_out"
        if code == "read_failed" or isinstance(step.node.config, (PositionsNode, SourceNode)):
            return "read_failed"
        return "not_computable"

    def on_step_running(self, step: Step, state: NodeResult) -> None:
        """
        持久化节点进入 running 状态。
        """
        self._publish(state, ())

    def on_step_waiting(
        self,
        step: Step,
        state: NodeResult,
        outcome: SourceResult | AdviceResult,
        wait_until: datetime,
        wait_reason: str,
    ) -> tuple[NodeResult, bool]:
        """
        持久化来源节点继续等待状态，并通知引擎保留在待重试队列中。
        """
        self._publish(state, ())
        return state, True

    def on_step_idle_wait(self, next_wakeup: datetime) -> None:
        """
        在存在待重试来源节点且暂无就绪步骤时短暂休眠，支持被中断或时钟滴答提前唤醒。
        """
        wait_seconds = max(0.001, min(0.1, (next_wakeup - self.clock.now()).total_seconds()))
        if not self.stop.is_set():
            self.wake.wait(wait_seconds)
            self.wake.clear()

    def on_step_settled(
        self,
        step: Step,
        state: NodeResult,
        deliveries: dict[str, PortDelivery] | None,
        *,
        gating: RouteGatingInput | None,
        fingerprints: Mapping[str, str],
        interrupt_route: RouteNode | None,
    ) -> tuple[NodeResult, dict[str, PortDelivery] | None]:
        """
        将节点终态、出口成员明细及可选有状态条件历史原子落盘。
        """
        if gating is not None and isinstance(step.node.config, RouteNode):
            return self._publish_gated_route(step, state, gating, fingerprints)
        member_batches = self._build_member_batches(step, deliveries)
        self._publish(
            state,
            member_batches,
            interrupt_route=interrupt_route,
            interrupt_fingerprints=fingerprints,
        )
        return state, deliveries

    def on_trade_batch(self, intents: tuple[Intent, ...], *, plan_seconds: int) -> Problem | None:
        """
        重验轮次活动状态、补齐单元交易环境后向执行服务提交本轮唯一交易批次。
        """
        unit_ids = tuple(dict.fromkeys(intent.position.unit_id for intent in intents))
        with self._uow.read() as tx:
            active = self._store.is_run_active(tx, self.run.run_id)
            units = {u.unit_id: u for u in self._ledger.units(tx, unit_ids)}
        if self.stop.is_set() or not active:
            raise RoundInterrupted
        typed_intents = tuple(
            replace(intent, environment=units[intent.position.unit_id].environment)
            if intent.position.unit_id in units
            else intent
            for intent in intents
        )
        try:
            self._execution.plan_batch(
                Batch(identity(), self.run.workflow_id, self.run.run_id, typed_intents, plan_seconds)
            )
        except Rejected as exc:
            if exc.problem.code not in _DEFERRED_CONTROL_REJECTIONS:
                raise
            return exc.problem
        return None

    def on_submission_problem(self, node_id: str, state: NodeResult, problem: Problem) -> NodeResult:
        """
        将批次交接被拒原因持久化到受影响的交易节点结果。
        """
        updated = replace(
            state,
            submission_problem=replace(problem, workflow_id=self.run.workflow_id, node_id=node_id),
        )
        self._publish(updated, ())
        return updated

    def on_trade_expired_before_plan(self, node_id: str, state: NodeResult) -> NodeResult:
        """
        将收拢前已过期的交易节点终态持久化。
        """
        self._publish(state, ())
        return state

    def on_round_finished(
        self,
        status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"],
        failure: Problem | None = None,
    ) -> None:
        """
        在短写事务内收敛本轮终态并记录结束日志。
        """
        with self._uow.write() as tx:
            current = self._store.get_run(tx, self.run.run_id)
            if current is not None and current.status == "running":
                self._on_end(tx, self.run, status, failure)
            else:
                return
        logger.info("run.finished", status=status, error_code=failure.code if failure else None)

    def _build_member_batches(
        self, step: Step, deliveries: dict[str, PortDelivery] | None
    ) -> tuple[PortMemberBatch, ...]:
        if deliveries is None:
            return ()
        batches: list[PortMemberBatch] = []
        if step.output_ports:
            for port_state in step.output_ports:
                pid = port_state.port.port_id
                delivery = deliveries.get(pid, PortDelivery(pid))
                if delivery.delivered:
                    batches.append(PortMemberBatch(pid, "delivered", delivery.delivered))
                if delivery.skipped:
                    batches.append(PortMemberBatch(pid, "skipped", delivery.skipped))
        else:
            delivery = deliveries.get("", PortDelivery(""))
            if delivery.delivered:
                batches.append(PortMemberBatch("", "delivered", delivery.delivered))
            if delivery.skipped:
                batches.append(PortMemberBatch("", "skipped", delivery.skipped))
        return tuple(batches)

    def _retry_publish_after_busy(self, tx: WriteTx, state: NodeResult, previous_error: Exception) -> bool:
        current = self._store.get_result(tx, state.result_id)
        if current == state:
            return True
        if self.clock.now() >= state.deadline:
            raise previous_error
        return False

    def _publish(
        self,
        state: NodeResult,
        member_batches: tuple[PortMemberBatch, ...],
        *,
        interrupt_route: RouteNode | None = None,
        interrupt_fingerprints: Mapping[str, str] | None = None,
    ) -> None:
        fp_map = interrupt_fingerprints or {}

        def publish(previous_error: Exception | None = None) -> None:
            with self._uow.write() as tx:
                current_run = self._store.get_run(tx, self.run.run_id)
                if self.stop.is_set() or current_run is None or current_run.status != "running":
                    raise RoundInterrupted
                if previous_error is not None and self._retry_publish_after_busy(tx, state, previous_error):
                    return
                self._store.publish_node_result(tx, state, member_batches)
                if interrupt_route is not None:
                    trading_day = self.clock.now().astimezone(BEIJING).date()
                    for rule in interrupt_route.rules:
                        if not rule_is_stateful(rule):
                            continue
                        fp = fp_map.get(rule.port_id)
                        if fp is None:
                            continue
                        self._store.interrupt_condition_streaks(
                            tx,
                            workflow_id=self.run.workflow_id,
                            node_id=state.node_id,
                            port_id=rule.port_id,
                            fingerprint=fp,
                            trading_date=trading_day,
                        )

        with logger.bind(node_id=state.node_id):
            try:
                publish()
            except SQLiteError as exc:
                if not _database_busy(exc) or self.clock.now() >= state.deadline:
                    raise
                logger.warning("node.publish_retry", status=state.status, error_code="busy")
                publish(exc)
        if state.status in ("running", "waiting"):
            logger.info("node.published", node_id=state.node_id, status=state.status, input_total=state.input_total)

    def _publish_gated_route(
        self,
        step: Step,
        state: NodeResult,
        gating: RouteGatingInput,
        fingerprints: Mapping[str, str],
    ) -> tuple[NodeResult, dict[str, PortDelivery]]:
        config = step.node.config
        assert isinstance(config, RouteNode)
        published_state: NodeResult | None = None
        published_deliveries: dict[str, PortDelivery] | None = None

        def publish(previous_error: Exception | None = None) -> None:
            nonlocal published_state, published_deliveries
            with self._uow.write() as tx:
                current_run = self._store.get_run(tx, self.run.run_id)
                if self.stop.is_set() or current_run is None or current_run.status != "running":
                    raise RoundInterrupted
                if previous_error is not None:
                    current = self._store.get_result(tx, state.result_id)
                    if current is not None and current.status in ("succeeded", "partial"):
                        published_state = current
                        return
                    if self.clock.now() >= state.deadline:
                        raise previous_error
                observed_at = self.clock.now()
                trading_day = observed_at.astimezone(BEIJING).date()
                existing_by_port = {
                    port_id: self._store.list_condition_history(
                        tx, self.run.workflow_id, step.node.node_id, port_id, fp, trading_day
                    )
                    for port_id, fp in fingerprints.items()
                }
                gated = apply_route_gating(
                    workflow_id=self.run.workflow_id,
                    node_id=step.node.node_id,
                    config=config,
                    gating=gating,
                    fingerprints=fingerprints,
                    existing_by_port=existing_by_port,
                    observed_at=observed_at,
                    trading_date=trading_day,
                    collapse=collapse_by_security,
                )
                incomputable_delivered = tuple(replace(m, trade_restricted=True) for m in gated.incomputable)
                deliveries_map: dict[str, PortDelivery] = {}
                batches: list[PortMemberBatch] = []
                for ps in step.output_ports:
                    pid = ps.port.port_id
                    if pid == ROUTE_INCOMPUTABLE_PORT_ID:
                        delivery = PortDelivery(pid, delivered=incomputable_delivered, skipped=gated.upstream_skipped)
                    else:
                        delivery = PortDelivery(
                            pid,
                            delivered=gated.by_port.get(pid, ()),
                            skipped=gated.skipped_by_port[pid],
                        )
                    deliveries_map[pid] = delivery
                    if delivery.delivered:
                        batches.append(PortMemberBatch(pid, "delivered", delivery.delivered))
                    if delivery.skipped:
                        batches.append(PortMemberBatch(pid, "skipped", delivery.skipped))
                status: Literal["succeeded", "partial"] = "partial" if gated.skipped else "succeeded"
                routed_total = len({member.subject for items in gated.by_port.values() for member in items})
                final_state = replace(
                    state,
                    status=status,
                    total=routed_total,
                    skipped_total=len(gated.skipped),
                    ports=sync_ports(state, status, deliveries_map),
                )
                self._store.publish_node_result(
                    tx,
                    final_state,
                    tuple(batches),
                    condition_history=gated.history_updates,
                )
                published_state = final_state
                published_deliveries = deliveries_map

        with logger.bind(node_id=state.node_id):
            try:
                publish()
            except SQLiteError as exc:
                if not _database_busy(exc) or self.clock.now() >= state.deadline:
                    raise
                logger.warning("node.publish_retry", status=state.status, error_code="busy")
                publish(exc)
        assert published_state is not None
        assert published_deliveries is not None
        return published_state, published_deliveries


@dataclass
class LiveRound:
    """
    持有单次实盘工作流轮次的运行器句柄，负责租约释放、中断唤醒并委托 WorkflowEngine 推进执行。
    """

    env: LiveRoundEnv
    run: Run
    steps: tuple[Step, ...]
    snapshots: dict[str, FormulaSnapshot]
    states: dict[str, NodeResult]
    stop: Event
    wake: Event = field(default_factory=Event)
    release_providers: Callable[[], None] | None = None

    def release_pins(self) -> None:
        """
        幂等释放本轮开始时固定的选股来源与行情实例租约。
        """
        callback, self.release_providers = self.release_providers, None
        if callback is not None:
            callback()

    def request_stop(self) -> None:
        """
        标记中断并立即唤醒处于重试等待中的轮次线程。
        """
        self.stop.set()
        self.wake.set()

    def drive(self) -> None:
        """
        调用统一增量步进器 WorkflowEngine 推进本轮直至结算、超时或中断。
        """
        WorkflowEngine(self.env, self.steps, self.snapshots, self.states).run()


__all__ = [
    "LiveRound",
    "LiveRoundEnv",
    "PinnedServiceView",
    "pin_providers",
]
