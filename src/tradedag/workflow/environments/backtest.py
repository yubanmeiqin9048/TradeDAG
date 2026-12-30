from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Literal

from tradedag_sdk.types import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Side

from tradedag.advice import AdviceResult, AdviceRouter, AdviceService, EphemeralAdviceProgress
from tradedag.formula.models import Formulas, PositionContext
from tradedag.market import MarketData
from tradedag.sources import EphemeralPublications, SourceResult, Sources
from tradedag.trading import LedgerState
from tradedag.trading.models import (
    FillRecord,
    Intent,
    OpenOrderSnapshot,
    OrderEventFacts,
    Position,
    SubmissionPermissions,
    Unit,
)
from tradedag.watchlist import (
    WatchlistDiff,
    WatchlistMember,
    WatchlistSkippedMember,
    WatchlistState,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
)

from ..condition_history import RouteGatingInput, apply_route_gating, rule_is_stateful
from ..engine import sync_ports
from ..graph import Step
from ..models import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelActionOutcome,
    ConditionHistoryRecord,
    NodeResult,
    OrderScope,
    PositionLimitActionRecord,
    PositionLimitDuration,
    PositionLimitOperation,
    ResultStatus,
    RouteNode,
    WatchlistEventFacts,
)
from ..nodes import PortDelivery, collapse_by_security

type BacktestConditionHistory = dict[
    tuple[str, str, str, str, date], dict[tuple[str, Security], ConditionHistoryRecord]
]


class BacktestRoundEnv:
    """
    纯内存历史回测与画布回放执行环境，实现 RoundEnvironment 协议。
    直接驱动 PointInTimeMarketData、PointInTimeSources、纯内存 LedgerState 与 WatchlistState，
    不接触任何 SQLite 连接或 UnitOfWork，供回测引擎复用同一 WorkflowEngine 内核而无需复制节点求值逻辑。
    """

    cancel_stamp_source: str = "bt_cancel:{scope}"
    check_trade_deadline_before_plan: bool = False
    use_round_plans: bool = False

    def __init__(
        self,
        *,
        workflow_id: str,
        run_id: str,
        entry_id: str,
        result_seconds: int,
        plan_seconds: int,
        deadline: datetime,
        trading_day_date: date,
        clock: Clock,
        market: MarketData,
        sources: Sources,
        formulas: Formulas,
        ledger_state: LedgerState,
        watchlist_state: WatchlistState,
        condition_history: BacktestConditionHistory | None = None,
        source_publications: EphemeralPublications | None = None,
        event_id: str | None = None,
        watchlist_event: WatchlistEventFacts | None = None,
        order_event: OrderEventFacts | None = None,
        open_orders_provider: Callable[[tuple[str, ...], str | None, Side | None], tuple[OpenOrderSnapshot, ...]]
        | None = None,
        fills_provider: Callable[[Unit], tuple[FillRecord, ...]] | None = None,
        on_cancel_order: Callable[
            [str, OrderScope, OpenOrderSnapshot, datetime, float], tuple[CancelActionOutcome, str | None]
        ]
        | None = None,
        on_trade_batch: Callable[[tuple[Intent, ...], int], Problem | None] | None = None,
        on_watchlist_diff: Callable[[str, WatchlistDiff], None] | None = None,
        held_days_fn: Callable[[date, date], int] | None = None,
        advice: AdviceService | AdviceRouter | None = None,
        advice_progress: EphemeralAdviceProgress | None = None,
        advice_reader: Callable[[date, datetime], AdviceResult] | None = None,
    ) -> None:
        self.workflow_id = workflow_id
        self.run_id = run_id
        self.entry_id = entry_id
        self.result_seconds = result_seconds
        self.plan_seconds = plan_seconds
        self.deadline = deadline
        self.trading_day_date = trading_day_date
        self.clock = clock
        self.market = market
        self.sources = sources
        self.formulas = formulas
        self.ledger_state = ledger_state
        self.watchlist_state = watchlist_state
        self.condition_history: BacktestConditionHistory = condition_history if condition_history is not None else {}
        self.source_publications = source_publications if source_publications is not None else EphemeralPublications()
        self._event_id = event_id
        self._watchlist_event = watchlist_event
        self._order_event = order_event
        self._open_orders_provider = open_orders_provider
        self._fills_provider = fills_provider
        self._on_cancel_order = on_cancel_order
        self._on_trade_batch = on_trade_batch
        self._on_watchlist_diff = on_watchlist_diff
        self._held_days_fn = held_days_fn if held_days_fn is not None else market.held_days
        self._advice = advice
        self._advice_progress = advice_progress if advice_progress is not None else EphemeralAdviceProgress()
        self._advice_reader = advice_reader
        self.watchlist_diffs: list[WatchlistDiff] = []
        self.trade_intents: list[Intent] = []

    def check_interrupt(self) -> None:
        """
        单次虚拟时钟推进同步完成，不触发线程中断。
        """

    def require_open_trading_day(self, day: date) -> None:
        """
        通过历史点位行情校验目标交易日是否开市。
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
        返回本次回测事件入口的触发事件标识与股票池/委托事件载荷。
        """
        return self._event_id, self._watchlist_event, self._order_event

    def read_position_context(
        self, pos_key: PositionKey, day: date, last: Decimal | None, *, need_held_days: bool
    ) -> PositionContext:
        """
        从纯内存 LedgerState 读取指定持仓上下文，无数据库访问。
        """
        return self.ledger_state.context(
            pos_key,
            day,
            last,
            need_held_days=need_held_days,
            held_days_fn=self._held_days_fn,
        )

    def read_unit_positions(self, unit_id: str, *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        从纯内存 LedgerState 读取指定交易单元的持仓。
        """
        return self.ledger_state.positions((unit_id,), as_of=as_of or self.trading_day_date)

    def read_unit(self, unit_id: str) -> Unit | None:
        """
        从纯内存 LedgerState 读取单个交易单元定义。
        """
        found = self.ledger_state.units((unit_id,))
        return found[0] if found else None

    def read_unit_day_start(self, unit_id: str, *, as_of: date) -> dict[PositionKey, int]:
        """
        从纯内存 LedgerState 读取指定交易单元的日初持仓股数。
        """
        return self.ledger_state.day_start_positions((unit_id,), as_of=as_of)

    def read_unit_trade_fills(self, unit: Unit) -> tuple[FillRecord, ...]:
        """
        通过回测成交回调读取指定单元的历史成交明细。
        """
        if self._fills_provider is None:
            return ()
        return self._fills_provider(unit)

    def read_unit_open_orders(self, unit: Unit) -> tuple[OpenOrderSnapshot, ...]:
        """
        通过回测在途委托回调读取指定单元的在途委托快照。
        """
        if self._open_orders_provider is None:
            return ()
        return self._open_orders_provider((unit.unit_id,), None, None)

    def read_source_candidates(self, plugin_id: str, strategy_id: str, day: date, deadline: datetime) -> SourceResult:
        """
        从历史点位来源读取当前虚拟时刻可见的选股结果。
        """
        ephemeral_fn = getattr(self.sources, "candidates_ephemeral", None)
        if callable(ephemeral_fn):
            result: SourceResult = ephemeral_fn(plugin_id, strategy_id, day, deadline, self.source_publications)
            return result
        return self.sources.candidates(plugin_id, strategy_id, day, deadline)

    def read_position_advice(self, day: date, deadline: datetime) -> AdviceResult:
        """
        从历史时点仓位建议通道读取当前虚拟时刻可见的外部建议仓位。
        """
        if self._advice_reader is not None:
            return self._advice_reader(day, deadline)
        if self._advice is None:
            raise Rejected(Problem("missing_input", "未选用仓位建议插件"))
        as_of = self.clock.now()
        real_dl_fn = getattr(self.market, "real_deadline", None)
        io_deadline = real_dl_fn(deadline) if callable(real_dl_fn) else deadline
        result = self._advice.read_at(day, as_of, io_deadline, self._advice_progress)
        virtual_received = (
            result.available_at if result.status == "complete" and result.available_at is not None else as_of
        )
        return replace(result, received_at=virtual_received)

    def read_watchlist_members(self, watchlist_id: str, *, now: datetime) -> tuple[WatchlistMember, ...]:
        """
        从纯内存 WatchlistState 读取股票池在虚拟时刻的有效成员。
        """
        _, members = self.watchlist_state.read_members(watchlist_id, now=now)
        return members

    def read_positions_for_units(self, unit_ids: tuple[str, ...], *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        从纯内存 LedgerState 读取指定单元列表在目标交易日的持仓。
        """
        return self.ledger_state.positions(unit_ids, as_of=as_of or self.trading_day_date)

    def read_units(self, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        """
        从纯内存 LedgerState 读取指定单元列表的定义。
        """
        return self.ledger_state.units(unit_ids)

    def list_open_orders(
        self, unit_ids: tuple[str, ...], *, workflow_id: str | None, side: Side | None
    ) -> tuple[OpenOrderSnapshot, ...]:
        """
        通过回测在途委托回调列出符合条件的在途委托。
        """
        if self._open_orders_provider is None:
            return ()
        return self._open_orders_provider(unit_ids, workflow_id, side)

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
        在纯内存 WatchlistState 上执行股票池写入并通知可选差异回调。
        """
        diff = self.watchlist_state.write_with_market(
            watchlist_id,
            operation,
            entries,
            self.market,
            at=now,
            deadline=deadline,
            update_existing=update_existing,
            skipped=skipped,
        )
        self.watchlist_diffs.append(diff)
        if self._on_watchlist_diff is not None:
            self._on_watchlist_diff(node_id, diff)
        return diff, f"bt_watchlist_write:{watchlist_id}"

    def prepare_cancel_permissions(self, node_id: str, now: datetime) -> SubmissionPermissions | None:
        """
        回测模式不校验实盘权限开关，直接允许模拟撤单。
        """
        return None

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
        委派给回测撤单回调处理单笔委托撤销；未提供回调时默认按已确认返回。
        """
        if self._on_cancel_order is not None:
            return self._on_cancel_order(node_id, scope, order, now, wait_seconds)
        return "confirmed", None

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
        在回测沙箱纯内存 LedgerState 上直接生效总仓位上限调整并返回执行记录。
        """
        del now
        unit = self.read_unit(unit_id)
        if unit is None:
            raise Rejected(Problem("not_found", f"交易单元 {unit_id} 不存在", node_id=node_id))
        prev, applied, changed = self.ledger_state.apply_position_limit_action(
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
        将回测执行中捕获的业务拒绝映射为节点状态。
        """
        code = exc.problem.code
        if code == "timeout":
            return "timed_out"
        if code == "expired":
            return "expired"
        if code == "read_failed":
            return "read_failed"
        if code in ("missing_input", "history_short", "warmup_short"):
            return "not_computable"
        return "failed"

    def on_step_running(self, step: Step, state: NodeResult) -> None:
        """
        纯内存回测不落盘中间 running 状态。
        """

    def on_step_waiting(
        self,
        step: Step,
        state: NodeResult,
        outcome: SourceResult | AdviceResult,
        wait_until: datetime,
        wait_reason: str,
    ) -> tuple[NodeResult, bool]:
        """
        来源或仓位建议未就绪时若具备合法的后续检查时刻且未越过截止与当日收盘则挂起等待，否则立即结算为 waiting。
        """
        del wait_reason
        if outcome.problem is None and outcome.next_check_at is not None:
            now = self.clock.now()
            next_at = min(wait_until, outcome.next_check_at)
            day_end = datetime.combine(self.trading_day_date, time(15, 0), BEIJING)
            if now < next_at < wait_until and next_at <= day_end:
                return state, True
        if isinstance(outcome, AdviceResult):
            default_msg = f"仓位建议 {outcome.plugin_id} 在当前虚拟时刻尚未发布就绪"
        else:
            default_msg = f"来源 {outcome.plugin_id}/{outcome.strategy_id} 在当前虚拟时刻尚未发布就绪"
        prob = outcome.problem or Problem("timeout", default_msg, node_id=step.node.node_id)
        settled = replace(state, status="waiting", problem=prob, ports=sync_ports(state, "waiting"))
        return settled, False

    def on_step_idle_wait(self, next_wakeup: datetime) -> None:
        """
        纯内存回测永不休眠等待。
        """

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
        在纯内存 condition_history 上应用有状态分流门控或在异常时中断连续计数。
        """
        if gating is not None and isinstance(step.node.config, RouteNode):
            observed_at = self.clock.now()
            trading_day = observed_at.astimezone(BEIJING).date()
            existing_by_port = {
                port_id: self._get_route_history(step.node.node_id, port_id, fp, trading_day)
                for port_id, fp in fingerprints.items()
            }
            gated = apply_route_gating(
                workflow_id=self.workflow_id,
                node_id=step.node.node_id,
                config=step.node.config,
                gating=gating,
                fingerprints=fingerprints,
                existing_by_port=existing_by_port,
                observed_at=observed_at,
                trading_date=trading_day,
                collapse=collapse_by_security,
            )
            for h in gated.history_updates:
                hist_map = self._get_route_history(h.node_id, h.port_id, h.fingerprint, h.trading_date)
                hist_map[(h.unit_id, h.security)] = h
            incomputable_delivered = tuple(replace(m, trade_restricted=True) for m in gated.incomputable)
            deliveries_map: dict[str, PortDelivery] = {}
            for ps in step.output_ports:
                pid = ps.port.port_id
                if pid == ROUTE_INCOMPUTABLE_PORT_ID:
                    deliveries_map[pid] = PortDelivery(
                        pid, delivered=incomputable_delivered, skipped=gated.upstream_skipped
                    )
                else:
                    deliveries_map[pid] = PortDelivery(
                        pid,
                        delivered=gated.by_port.get(pid, ()),
                        skipped=gated.skipped_by_port.get(pid, ()),
                    )
            status: Literal["succeeded", "partial"] = "partial" if gated.skipped else "succeeded"
            routed_total = len({member.subject for items in gated.by_port.values() for member in items})
            final_state = replace(
                state,
                status=status,
                total=routed_total,
                skipped_total=len(gated.skipped),
                ports=sync_ports(state, status, deliveries_map),
            )
            return final_state, deliveries_map

        if interrupt_route is not None:
            observed_at = self.clock.now()
            trading_day = observed_at.astimezone(BEIJING).date()
            for rule in interrupt_route.rules:
                if not rule_is_stateful(rule):
                    continue
                fp = fingerprints.get(rule.port_id)
                if fp is None:
                    continue
                hist_map = self._get_route_history(step.node.node_id, rule.port_id, fp, trading_day)
                for k, prev in list(hist_map.items()):
                    hist_map[k] = replace(
                        prev,
                        streak_count=0,
                        streak_started_at=None,
                        last_status="interrupted",
                        last_observed_at=observed_at,
                    )
        return state, deliveries

    def on_trade_batch(self, intents: tuple[Intent, ...], *, plan_seconds: int) -> Problem | None:
        """
        补齐单元交易环境、记录本轮意图并触发可选的同刻交易批次规划回调。
        """
        units = {u.unit_id: u for u in self.ledger_state.units(tuple({i.position.unit_id for i in intents}))}
        typed_intents = tuple(
            replace(i, environment=units[i.position.unit_id].environment) if i.position.unit_id in units else i
            for i in intents
        )
        self.trade_intents.extend(typed_intents)
        if self._on_trade_batch is not None:
            return self._on_trade_batch(typed_intents, plan_seconds)
        return None

    def on_submission_problem(self, node_id: str, state: NodeResult, problem: Problem) -> NodeResult:
        """
        记录回测批次交接问题。
        """
        return replace(
            state,
            submission_problem=replace(problem, workflow_id=self.workflow_id, node_id=node_id),
        )

    def on_trade_expired_before_plan(self, node_id: str, state: NodeResult) -> NodeResult:
        """
        返回收拢前过期的交易节点状态。
        """
        return state

    def on_round_finished(
        self,
        status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"],
        failure: Problem | None = None,
    ) -> None:
        """
        纯内存回测结束不落盘。
        """

    def _get_route_history(
        self,
        node_id: str,
        port_id: str,
        fingerprint: str,
        trading_day: date,
    ) -> dict[tuple[str, Security], ConditionHistoryRecord]:
        key = (self.workflow_id, node_id, port_id, fingerprint, trading_day)
        return self.condition_history.setdefault(key, {})


__all__ = [
    "BacktestConditionHistory",
    "BacktestRoundEnv",
]
