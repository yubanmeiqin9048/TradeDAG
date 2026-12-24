"""
单轮推进：按节点至多计算一次，按输出端口原子交付并消费本轮已完整持久化的集合。
"""

from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, OperationalError
from threading import Event, Lock
from time import monotonic_ns
from typing import Any, Literal

from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security
from contracts.data import Stamp
from contracts.dry_run import DryRunEventSample
from contracts.execution import Batch, Intent
from contracts.formulas import ConstantValue, Dependencies, FormulaOutputValue, FormulaSnapshot, SetStatSummary
from contracts.ledger import UnitRiskChange, UnitRiskConstraint, merge_unit_risk_constraints
from contracts.sources import SourceResult
from contracts.watchlists import WatchlistDiff, WatchlistSkippedMember, WatchlistSnapshotField
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelActionOutcome,
    CancelNode,
    ComputedValue,
    ComputeNode,
    ConditionEvaluation,
    EntryEvent,
    Member,
    MemberCancelAction,
    MemberHolding,
    MemberOpenOrder,
    Node,
    NodeResult,
    OpenOrdersNode,
    OrderEventFacts,
    PortResult,
    PositionsNode,
    ResultStatus,
    RouteNode,
    Run,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TradeNode,
    TriggerNode,
    UnitRiskAction,
    UnitRiskEventFacts,
    UnitRiskNode,
    WatchlistNode,
    WatchlistWriteNode,
)
from diagnostics import logger
from market.calendar import closed_session_cutoff
from market.service import MarketRouter
from scheduler.calculation import (
    Evidence,
    RoundCache,
    TradePriceEvaluation,
    _collapse_by_security,
    calculate_compute_detailed,
    calculate_route,
    calculate_sort,
    calculate_trade_pricing,
    evaluate_trade_sizing,
    evaluate_unit_risk_cap,
    global_control_member,
    trade_member_units,
)
from scheduler.collections import combine, order_key
from scheduler.commands import WorkflowCommands
from scheduler.condition_history import (
    RouteGatingInput,
    apply_route_gating,
    condition_fingerprint,
    has_stateful_rules,
    rule_is_stateful,
)
from scheduler.graph import Step
from scheduler.store import SubmissionGate, dump, identity
from scheduler.watchlists import WatchlistWriteEntry, WatchlistWriteOrigin
from sources.service import SourcesRouter
from storage.workflows import PortMemberBatch


class _Interrupted(Exception):
    pass


def _database_busy(exc: Exception) -> bool:
    return isinstance(exc, OperationalError) and (getattr(exc, "sqlite_errorcode", 0) & 255) in (
        SQLITE_BUSY,
        SQLITE_LOCKED,
    )


def _input_total(step: Step, rows: dict[tuple[str, str], tuple[Member, ...]]) -> int:
    valid = (
        member.subject
        for inp in step.inputs
        for member in rows[inp.source_node_id, inp.source_port_id]
        if member.problem is None
    )
    if isinstance(step.node.config, SetNode):
        return len(set(valid))
    return sum(1 for _ in valid)


_DEFERRED_CONTROL_REJECTIONS = frozenset({"unauthorized", "paused", "expired"})


def _trade_dependencies(steps: tuple[Step, ...], trades: set[str]) -> set[str]:
    required = trades.copy()
    for step in reversed(steps):
        if step.node.node_id in required:
            required.update(step.parents)
    return required


def _trade_first_steps(steps: tuple[Step, ...], required: set[str]) -> list[Step]:
    return sorted(steps, key=lambda step: step.node.node_id not in required)


def _next_source_read_at(wait_until: datetime, outcome: SourceResult) -> datetime:
    return min(wait_until, outcome.next_check_at or wait_until)


def _rejudge_incomputable_delivery(delivery: PortDelivery) -> tuple[Member, ...]:
    rejudged = tuple(
        replace(
            m,
            problem=None,
            evaluations=(),
            matched_port_id=None,
            stop_reason=None,
            trade_restricted=True,
        )
        for m in delivery.delivered
    )
    return rejudged + delivery.skipped


def _trade_intents(
    node: Node,
    state: NodeResult,
    sequence: int,
    member: Member,
    *,
    pricing_by_pos: dict[tuple[str, PositionKey], TradePriceEvaluation] | None = None,
    evaluated: dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]],
    batch_sizes: Counter[str],
) -> tuple[Intent, ...]:
    cfg = node.config
    assert isinstance(cfg, TradeNode)
    target_units = trade_member_units(cfg, member)
    if not target_units:
        return ()
    intents: list[Intent] = []
    for uid in target_units:
        pos = PositionKey(uid, member.security)
        ev = pricing_by_pos.get((node.node_id, pos)) if pricing_by_pos is not None else None
        val, min_val, problem = evaluated.get((member.security, uid), (None, None, None))
        intents.append(
            Intent(
                identity(),
                state.result_id,
                node.node_id,
                sequence,
                pos,
                cfg.action,
                cfg.sizing,
                cfg.rule,
                state.deadline,
                deadline_reason=state.deadline_reason,
                resolved_base_price=ev.base_price if ev is not None else None,
                pricing_input_ids=ev.input_ids if ev is not None else (),
                pricing_realtime=ev.realtime if ev is not None else None,
                pricing_observed_at=ev.observed_at if ev is not None else None,
                pricing_error=ev.error if ev is not None else None,
                sizing_value=val,
                min_delta_value=min_val,
                batch_size=batch_sizes[uid] or None,
                max_buy_count=cfg.max_buy_count if cfg.action == "buy" else None,
                sizing_problem=problem,
            )
        )
    return tuple(intents)


@dataclass(frozen=True)
class PortDelivery:
    """
    单个输出端口（或终端节点自身）在节点一次计算后产出的成员集合。
    """

    port_id: str
    delivered: tuple[Member, ...] = ()
    skipped: tuple[Member, ...] = ()


@dataclass(frozen=True)
class NodeExecution:
    """
    单个节点一次计算完成的全部出口交付与节点状态；提交前不向任何出口或存储写入部分结果。
    """

    status: Literal["succeeded", "partial", "not_computable", "failed"]
    deliveries: tuple[PortDelivery, ...]
    problem: Problem | None = None
    total: int | None = None
    skipped_total: int | None = None
    gating: RouteGatingInput | None = None
    watchlist_diff: WatchlistDiff | None = None
    set_stats: tuple[SetStatSummary, ...] = ()
    unit_risk_actions: tuple[UnitRiskAction, ...] = ()


def _has_problem(condition: ConditionEvaluation) -> bool:
    return bool(condition.problem) or any(_has_problem(item) for item in condition.items)


@dataclass(frozen=True)
class _PublishedPlan:
    node_id: str
    outcome: NodeExecution
    evidence: Evidence

    def replay(self, step: Step, evidence: Evidence) -> NodeExecution:
        """
        沿用首次计算的输入及其原期限，排序名次仍归属本次发布的节点。
        """
        evidence.merge(self.evidence)
        if not isinstance(step.node.config, SortNode):
            return self.outcome
        delivery = self.outcome.deliveries[0]
        ranked = tuple(replace(member, sort_node_id=step.node.node_id) for member in delivery.delivered)
        return replace(self.outcome, deliveries=(replace(delivery, delivered=ranked),))


type _PlanKey = tuple[str, str, str, date, date]


class _RoundPlans:
    """
    仅复用同轮、同一已发布出口上的重复纯计算。分流与截取可继续共享下游，排序产生独立名次来源。
    """

    def __init__(self, steps: tuple[Step, ...]) -> None:
        configs = {
            step.node.node_id: dump(step.node.config)
            for step in steps
            if step.node.enabled
            and isinstance(step.node.config, (RouteNode, SortNode, TakeNode))
            and not (isinstance(step.node.config, RouteNode) and has_stateful_rules(step.node.config))
        }
        counts = Counter(configs.values())
        self.configs = {node_id: config for node_id, config in configs.items() if counts[config] > 1}
        self.published: dict[_PlanKey, _PublishedPlan] = {}
        self.origins: dict[str, str] = {}

    def key(self, step: Step, now: datetime) -> _PlanKey | None:
        """
        输入端口限定了有序成员、持仓上下文及交易限制；跨日或跨收盘边界重新求值。
        """
        config = self.configs.get(step.node.node_id)
        if config is None:
            return None
        binding = step.inputs[0]
        origin = self.origins.get(binding.source_node_id, binding.source_node_id)
        local = now.astimezone(BEIJING)
        return origin, binding.source_port_id, config, local.date(), closed_session_cutoff(local)

    def record(self, key: _PlanKey, step: Step, outcome: NodeExecution, evidence: Evidence) -> None:
        """
        子条件的不可计算原因也含节点身份，即便组合判定成功也不能跨节点沿用。
        """
        if outcome.status != "succeeded":
            return
        previous = self.published.get(key)
        if previous is not None:
            if not isinstance(step.node.config, SortNode):
                self.origins[step.node.node_id] = previous.node_id
            return
        if isinstance(step.node.config, RouteNode) and any(
            _has_problem(rule.condition)
            for delivery in outcome.deliveries
            for member in delivery.delivered
            for rule in member.evaluations
        ):
            return
        self.published[key] = _PublishedPlan(step.node.node_id, outcome, evidence)


def _sync_ports(
    state: NodeResult,
    status: ResultStatus,
    deliveries: dict[str, PortDelivery] | None = None,
    *,
    input_total: int | None = None,
    control_route: bool = False,
) -> tuple[PortResult, ...]:
    if not state.ports:
        return ()
    effective_input = state.input_total if input_total is None else input_total
    if deliveries is None:
        return tuple(
            replace(port, status=status, total=0, skipped_total=0, input_total=effective_input, hit_ratio=None)
            for port in state.ports
        )
    updated: list[PortResult] = []
    for port in state.ports:
        delivery = deliveries.get(port.port_id, PortDelivery(port.port_id))
        port_total = len(delivery.delivered)
        if status == "not_computable":
            port_status: ResultStatus = "not_computable"
        elif control_route:
            port_status = "succeeded" if port_total > 0 else "skipped"
        elif delivery.skipped:
            port_status = "partial"
        else:
            port_status = "succeeded"
        hit_ratio = (
            port_total / effective_input if effective_input > 0 and port_status in ("succeeded", "partial") else None
        )
        updated.append(
            replace(
                port,
                status=port_status,
                total=port_total,
                skipped_total=len(delivery.skipped),
                input_total=effective_input,
                hit_ratio=hit_ratio,
            )
        )
    return tuple(updated)


def _merge_computed_values(
    base: tuple[ComputedValue, ...], extra: tuple[ComputedValue, ...]
) -> tuple[ComputedValue, ...]:
    if not extra:
        return base
    merged: dict[tuple[str, str], ComputedValue] = {(cv.source_node_id, cv.name): cv for cv in base}
    for cv in extra:
        merged[(cv.source_node_id, cv.name)] = cv
    return tuple(merged[key] for key in sorted(merged))


def _collect_start_context(
    step: Step,
    states: dict[str, NodeResult],
    start_scalars: dict[tuple[str, str], tuple[ComputedValue, ...]],
    order_events: dict[tuple[str, str], OrderEventFacts],
    risk_events: dict[tuple[str, str], UnitRiskEventFacts],
    event: EntryEvent | DryRunEventSample | None,
) -> tuple[tuple[ComputedValue, ...], OrderEventFacts | None, UnitRiskEventFacts | None]:
    scalars: tuple[ComputedValue, ...] = ()
    order_event = None
    unit_risk_event = None
    for inp in step.start_inputs:
        upstream = states.get(inp.source_node_id)
        if upstream is None:
            if event is not None:
                order_event = order_event or event.order_event
                unit_risk_event = unit_risk_event or event.unit_risk_event
            continue
        status = next((port.status for port in upstream.ports if port.port_id == inp.source_port_id), upstream.status)
        if status not in ("succeeded", "partial"):
            continue
        key = (inp.source_node_id, inp.source_port_id)
        scalars = _merge_computed_values(scalars, start_scalars.get(key, ()))
        order_event = order_event or order_events.get(key)
        unit_risk_event = unit_risk_event or risk_events.get(key)
    return scalars, order_event, unit_risk_event


def _upstream_control_action(
    step: Step,
    states: dict[str, NodeResult],
    port_status: Callable[[str, str], ResultStatus],
) -> Literal["run", "skip", "block"]:
    for inp in step.inputs:
        ps = port_status(inp.source_node_id, inp.source_port_id)
        if ps == "skipped":
            return "skip"
        if ps not in ("succeeded", "partial"):
            return "block"
    start_statuses = [
        port_status(inp.source_node_id, inp.source_port_id) for inp in step.start_inputs if inp.source_node_id in states
    ]
    if start_statuses and not any(ps in ("succeeded", "partial") for ps in start_statuses):
        return "skip" if all(ps == "skipped" for ps in start_statuses) else "block"
    return "run"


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


def pin_providers(sources: Any, market: Any) -> tuple[Any, Any, Callable[[], None]]:
    """
    若来源或行情对象为路由器实例，固定当前代次实例并返回幂等释放回调。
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
    pinned_market = market_lease.value if market_lease is not None else market
    released = False
    lock = Lock()

    def release() -> None:
        nonlocal released
        with lock:
            if released:
                return
            released = True
        if market_lease is not None:
            market_lease.release()
        if sources_lease is not None:
            sources_lease.release()

    return pinned_sources, pinned_market, release


@dataclass
class Round:
    """
    计算缓存和完整集合仅属于此轮；外部调用返回后重验期限和持久化控制状态。
    """

    service: WorkflowCommands
    run: Run
    steps: tuple[Step, ...]
    snapshots: dict[str, FormulaSnapshot]
    states: dict[str, NodeResult]
    stop: Event
    event: EntryEvent | None = None
    wake: Event = field(default_factory=Event)
    release_providers: Callable[[], None] | None = None
    source_deadlines: dict[str, tuple[datetime, str]] = field(default_factory=dict)
    _rank_backed: dict[tuple[str, str], bool] = field(default_factory=dict)
    _source_snapshots: dict[str, frozenset[Security]] = field(default_factory=dict)
    _trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation] = field(default_factory=dict)
    _trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]] = field(
        default_factory=dict
    )
    _start_scalars: dict[tuple[str, str], tuple[ComputedValue, ...]] = field(default_factory=dict)
    _start_order_events: dict[tuple[str, str], OrderEventFacts] = field(default_factory=dict)
    _start_unit_risk_events: dict[tuple[str, str], UnitRiskEventFacts] = field(default_factory=dict)
    _pending_risk_candidates: dict[str, list[UnitRiskConstraint]] = field(default_factory=dict)
    _pending_risk_node_actions: dict[str, list[UnitRiskAction]] = field(default_factory=dict)
    _error_risk_units: set[str] = field(default_factory=set)

    def release_pins(self) -> None:
        """
        幂等释放本轮开始时固定的选股来源与行情实例租约。
        """
        callback, self.release_providers = self.release_providers, None
        if callback is not None:
            callback()

    def _port_status(self, node_id: str, port_id: str) -> ResultStatus:
        state = self.states[node_id]
        for port in state.ports:
            if port.port_id == port_id:
                return port.status
        return state.status

    def request_stop(self) -> None:
        """
        标记中断并立即唤醒处于重试等待中的轮次线程。
        """
        self.stop.set()
        self.wake.set()

    def drive(self) -> None:
        """
        按依赖推进；每节点至多计算一次并按出口原子发布，所有交易路径终结后才允许交一个批次。
        """
        svc = self.service
        r = self.run
        rows: dict[tuple[str, str], tuple[Member, ...]] = {}
        self._rank_backed.clear()
        self._trade_pricing.clear()
        self._trade_sizing.clear()
        self._source_snapshots.clear()
        self._start_scalars.clear()
        self._start_order_events.clear()
        self._start_unit_risk_events.clear()
        self._pending_risk_candidates.clear()
        self._pending_risk_node_actions.clear()
        self._error_risk_units.clear()
        cache = RoundCache()
        plans = _RoundPlans(self.steps)
        next_read: dict[str, datetime] = {}
        steps = self.steps
        trades = {s.node.node_id for s in steps if isinstance(s.node.config, TradeNode)}
        required = _trade_dependencies(steps, trades)
        remaining = _trade_first_steps(steps, required)
        active_node: str | None = None
        phase = "节点执行"
        try:
            while remaining:
                if self.stop.is_set():
                    raise _Interrupted
                now = svc.clock.now()
                if now >= r.deadline:
                    self._finish("timed_out")
                    return
                progress = False
                for step in remaining.copy():
                    nid = step.node.node_id
                    if trades and nid not in required:
                        break
                    if any(self.states[i].status in ("waiting", "running") for i in step.parents):
                        continue
                    if nid in next_read and now < next_read[nid]:
                        continue
                    parent_bounds = [
                        (r.deadline, "本轮最长运行期限"),
                        *(
                            (self.states[i].deadline, self.states[i].deadline_reason or "本轮最长运行期限")
                            for i in step.parents
                        ),
                    ]
                    initial_deadline, initial_reason = min(parent_bounds, key=lambda item: item[0])
                    evidence = Evidence(
                        initial_deadline,
                        {s.input_id: s for i in step.parents for s in self.states[i].inputs},
                        deadline_reason=initial_reason,
                    )
                    state = self.states[nid]
                    active_node = nid
                    started = monotonic_ns()
                    phase = "节点状态写入"
                    member_batches: list[PortMemberBatch] = []
                    deliveries_by_port: dict[str, PortDelivery] | None = None
                    plan_key = None
                    outcome = None
                    if not step.node.enabled:
                        state = replace(
                            state,
                            status="disabled",
                            total=0,
                            skipped_total=0,
                            problem=None,
                            ports=_sync_ports(state, "disabled"),
                        )
                    elif (action := _upstream_control_action(step, self.states, self._port_status)) == "skip":
                        state = replace(
                            state,
                            status="skipped",
                            total=0,
                            skipped_total=0,
                            problem=None,
                            ports=_sync_ports(state, "skipped"),
                        )
                    elif action == "block":
                        block_msg = "上游未完整成功"
                        if isinstance(step.node.config, WatchlistWriteNode):
                            block_msg = (
                                "依赖的上游读取或公共计算失败，覆盖已中止并保留原股票池"
                                if step.node.config.operation == "replace"
                                else "上游存在读取或公共计算失败，已保留原股票池"
                            )
                        state = replace(
                            state,
                            status="blocked",
                            total=0,
                            skipped_total=0,
                            problem=Problem("blocked", block_msg, node_id=nid),
                            ports=_sync_ports(state, "blocked"),
                        )
                    else:
                        try:
                            state = replace(state, input_total=_input_total(step, rows))
                            self._check(evidence)
                            running_deadline, running_reason = self.source_deadlines.get(
                                nid, (evidence.deadline, evidence.deadline_reason)
                            )
                            self._publish(
                                replace(
                                    state,
                                    status="running",
                                    deadline=running_deadline,
                                    deadline_reason=running_reason,
                                    inputs=tuple(evidence.stamps.values()),
                                    ports=_sync_ports(state, "running"),
                                ),
                                (),
                            )
                            phase = "节点计算"
                            plan_key = plans.key(step, svc.clock.now())
                            shared = plans.published.get(plan_key) if plan_key is not None else None
                            if shared is not None:
                                outcome = shared.replay(step, evidence)
                            else:
                                with logger.bind(node_id=nid):
                                    outcome = self._execute_node(step, rows, cache, evidence)
                            if isinstance(outcome, SourceResult):
                                wait_until, wait_reason = self.source_deadlines[nid]
                                next_read[nid] = _next_source_read_at(wait_until, outcome)
                                phase = "来源等待状态写入"
                                self._publish(
                                    replace(
                                        state,
                                        status="waiting",
                                        deadline=wait_until,
                                        deadline_reason=wait_reason,
                                        problem=outcome.problem,
                                        ports=_sync_ports(state, "waiting"),
                                    ),
                                    (),
                                )
                                active_node = None
                                continue
                            self._check(evidence)
                            deliveries_by_port = {d.port_id: d for d in outcome.deliveries}
                            if step.output_ports:
                                total = 0
                                skipped_total = 0
                                for port_state in step.output_ports:
                                    pid = port_state.port.port_id
                                    delivery = deliveries_by_port.get(pid, PortDelivery(pid))
                                    deliveries_by_port[pid] = delivery
                                    total += len(delivery.delivered)
                                    skipped_total += len(delivery.skipped)
                                    if delivery.delivered:
                                        member_batches.append(PortMemberBatch(pid, "delivered", delivery.delivered))
                                    if delivery.skipped:
                                        member_batches.append(PortMemberBatch(pid, "skipped", delivery.skipped))
                                if outcome.total is not None:
                                    total = outcome.total
                                if outcome.skipped_total is not None:
                                    skipped_total = outcome.skipped_total
                                effective_input = total + skipped_total if not step.inputs else state.input_total
                                next_ports = _sync_ports(
                                    state,
                                    outcome.status,
                                    deliveries_by_port,
                                    input_total=effective_input,
                                    control_route=isinstance(step.node.config, RouteNode)
                                    and step.node.config.flow_mode == "control",
                                )
                            else:
                                delivery = deliveries_by_port.get("", PortDelivery(""))
                                deliveries_by_port[""] = delivery
                                total = outcome.total if outcome.total is not None else len(delivery.delivered)
                                skipped_total = (
                                    outcome.skipped_total
                                    if outcome.skipped_total is not None
                                    else len(delivery.skipped)
                                )
                                if delivery.delivered:
                                    member_batches.append(PortMemberBatch("", "delivered", delivery.delivered))
                                if delivery.skipped:
                                    member_batches.append(PortMemberBatch("", "skipped", delivery.skipped))
                                effective_input = total + skipped_total if not step.inputs else state.input_total
                                next_ports = ()
                            state = replace(
                                state,
                                status=outcome.status,
                                total=total,
                                skipped_total=skipped_total,
                                input_total=effective_input,
                                problem=outcome.problem,
                                ports=next_ports,
                                watchlist_diff=outcome.watchlist_diff,
                                set_stats=outcome.set_stats,
                                unit_risk_actions=outcome.unit_risk_actions,
                            )
                        except Rejected as exc:
                            if isinstance(step.node.config, UnitRiskNode):
                                self._error_risk_units.update(step.node.config.unit_ids)
                            p = replace(exc.problem, workflow_id=r.workflow_id, node_id=nid)
                            code = p.code
                            status: ResultStatus = (
                                "expired"
                                if code == "expired"
                                else "timed_out"
                                if code == "timeout"
                                else "read_failed"
                                if code == "read_failed" or isinstance(step.node.config, (PositionsNode, SourceNode))
                                else "not_computable"
                            )
                            state = replace(
                                state,
                                status=status,
                                total=0,
                                skipped_total=0,
                                problem=p,
                                ports=_sync_ports(state, status),
                            )
                            member_batches = []
                            deliveries_by_port = None
                    state = replace(
                        state,
                        deadline=evidence.deadline,
                        deadline_reason=evidence.deadline_reason,
                        inputs=tuple(evidence.stamps.values()),
                    )
                    phase = "节点结果写入"
                    if (
                        isinstance(step.node.config, RouteNode)
                        and isinstance(outcome, NodeExecution)
                        and outcome.gating is not None
                        and has_stateful_rules(step.node.config)
                        and state.status in ("succeeded", "partial")
                    ):
                        state, deliveries_by_port = self._publish_gated_route(step, state, outcome.gating)
                    else:
                        interrupt_route = (
                            step.node.config
                            if isinstance(step.node.config, RouteNode)
                            and has_stateful_rules(step.node.config)
                            and state.status not in ("succeeded", "partial", "disabled")
                            else None
                        )
                        self._publish(state, tuple(member_batches), interrupt_route=interrupt_route)
                    report = logger.warning if state.problem else logger.info
                    report(
                        "node.finished",
                        node_id=nid,
                        status=state.status,
                        input_total=state.input_total,
                        output_total=state.total,
                        skipped_total=state.skipped_total,
                        ports={port.port_id: port.total for port in state.ports},
                        error_code=state.problem.code if state.problem else None,
                        duration_ms=(monotonic_ns() - started) // 1_000_000,
                    )
                    active_node = None
                    if state.status in ("succeeded", "partial") and deliveries_by_port is not None:
                        if plan_key is not None and isinstance(outcome, NodeExecution):
                            plans.record(plan_key, step, outcome, evidence)
                        if step.output_ports:
                            node_rank_backed = self._output_rank_backed(step)
                            for port_state in step.output_ports:
                                pid = port_state.port.port_id
                                delivery = deliveries_by_port[pid]
                                self._rank_backed[nid, pid] = node_rank_backed
                                if isinstance(step.node.config, RouteNode) and pid == ROUTE_INCOMPUTABLE_PORT_ID:
                                    rows[nid, pid] = _rejudge_incomputable_delivery(delivery)
                                else:
                                    rows[nid, pid] = delivery.delivered + delivery.skipped
                        else:
                            delivery = deliveries_by_port[""]
                            rows[nid, ""] = delivery.delivered + delivery.skipped
                    remaining.remove(step)
                    if nid in trades:
                        trades.remove(nid)
                        if not trades and svc.clock.now() < r.deadline:
                            self._plan(steps, rows)
                    progress = True
                if remaining and not progress:
                    soon = min([r.deadline] + [t for k, t in next_read.items() if self.states[k].status == "waiting"])
                    wait_seconds = max(0.001, min(0.1, (soon - svc.clock.now()).total_seconds()))
                    if not self.stop.is_set():
                        self.wake.wait(wait_seconds)
                        self.wake.clear()
            if svc.clock.now() >= r.deadline:
                self._finish("timed_out")
                return
            if self._pending_risk_candidates:
                has_public_failure = any(
                    s.status in ("read_failed", "timed_out", "failed", "interrupted") for s in self.states.values()
                )
                self._commit_pending_unit_risk_constraints(
                    abort_reason="同轮存在公共读取或执行失败，已保留原约束" if has_public_failure else None
                )
            statuses = {s.status for s in self.states.values()}
            active_statuses = statuses - {"skipped"}
            self._finish(
                "succeeded"
                if active_statuses == {"succeeded"}
                else "partial"
                if active_statuses & {"succeeded", "partial"}
                else "failed"
            )
        except _Interrupted:
            self._finish("interrupted")
        except Exception as exc:
            failure = None
            if active_node is not None:
                current = self.states[active_node]
                busy = _database_busy(exc)
                logger.exception(
                    "node.failed",
                    node_id=active_node,
                    phase=phase,
                    input_total=state.input_total,
                    error_code="busy" if busy else None,
                    duration_ms=(monotonic_ns() - started) // 1_000_000,
                )
                message = f"{phase}失败"
                if busy:
                    message += "，数据库被锁定"
                if current.input_total:
                    message += f"，已接收 {current.input_total} 个有效输入成员"
                failure = Problem("busy" if busy else "blocked", message, r.workflow_id, node_id=active_node)
            self._finish("failed", failure)
            raise

    def _plan(self, steps: tuple[Step, ...], rows: dict[tuple[str, str], tuple[Member, ...]]) -> None:
        svc, r = self.service, self.run
        intents = []
        for step in steps:
            n = step.node
            cfg = n.config
            state = self.states[n.node_id]
            if not isinstance(cfg, TradeNode) or state.status not in ("succeeded", "partial"):
                continue
            if svc.clock.now() >= state.deadline:
                expired_msg = (
                    f"收拢前结果已过期（{state.deadline_reason}）" if state.deadline_reason else "收拢前结果已过期"
                )
                self._publish(
                    replace(state, status="expired", problem=Problem("expired", expired_msg, node_id=n.node_id)),
                    (),
                )
                continue
            valid_members = tuple(m for m in rows[n.node_id, ""] if m.problem is None and not m.trade_restricted)
            unit_secs: dict[str, set[Security]] = {}
            for m in valid_members:
                for uid in trade_member_units(cfg, m):
                    unit_secs.setdefault(uid, set()).add(m.security)
            batch_sizes = Counter({uid: len(secs) for uid, secs in unit_secs.items()})
            evaluated = self._trade_sizing.get(n.node_id, {})
            for sequence, m in enumerate(valid_members, 1):
                intents.extend(
                    _trade_intents(
                        n,
                        state,
                        sequence,
                        m,
                        pricing_by_pos=self._trade_pricing,
                        evaluated=evaluated,
                        batch_sizes=batch_sizes,
                    )
                )
        if intents:
            unit_ids = tuple(dict.fromkeys(intent.position.unit_id for intent in intents))
            with svc.uow.read() as tx:
                active = svc.store.is_run_active(tx, r.run_id)
                units = {u.unit_id: u for u in svc.ledger.units(tx, unit_ids)}
            if self.stop.is_set() or not active:
                raise _Interrupted
            typed_intents = tuple(
                replace(intent, environment=units[intent.position.unit_id].environment)
                if intent.position.unit_id in units
                else intent
                for intent in intents
            )
            problem = None
            try:
                svc.execution.plan_batch(
                    Batch(identity(), r.workflow_id, r.run_id, typed_intents, self.run.plan_seconds)
                )
            except Rejected as exc:
                if exc.problem.code not in _DEFERRED_CONTROL_REJECTIONS:
                    raise
                problem = exc.problem
            if problem is not None:
                self._publish_submission_problem(intents, problem)

    def _publish_submission_problem(self, intents: list[Intent], problem: Problem) -> None:
        for node_id in dict.fromkeys(intent.node_id for intent in intents):
            state = self.states[node_id]
            self._publish(
                replace(
                    state,
                    submission_problem=replace(problem, workflow_id=self.run.workflow_id, node_id=node_id),
                ),
                (),
            )

    def _finish(
        self,
        status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"],
        failure: Problem | None = None,
    ) -> None:
        with self.service.uow.write() as tx:
            if self.service._require_run(tx, self.run.run_id).status == "running":
                self.service._end(tx, self.run, status, failure)
            else:
                return
        logger.info("run.finished", status=status, error_code=failure.code if failure else None)

    def _retry_publish_after_busy(self, tx, state: NodeResult, previous_error: OperationalError) -> bool:
        if self.service._require_result(tx, state.result_id) == state:
            return True
        if self.service.clock.now() >= state.deadline:
            raise previous_error
        return False

    def _publish(
        self,
        state: NodeResult,
        member_batches: tuple[PortMemberBatch, ...],
        *,
        interrupt_route: RouteNode | None = None,
    ) -> None:
        def publish(previous_error: OperationalError | None = None) -> None:
            with self.service.uow.write() as tx:
                if self.stop.is_set() or self.service._require_run(tx, self.run.run_id).status != "running":
                    raise _Interrupted
                if previous_error is not None and self._retry_publish_after_busy(tx, state, previous_error):
                    return
                self.service.store.publish_node_result(tx, state, member_batches)
                if interrupt_route is not None:
                    trading_day = self.service.clock.now().astimezone(BEIJING).date()
                    for rule in interrupt_route.rules:
                        if not rule_is_stateful(rule):
                            continue
                        fp = condition_fingerprint(
                            interrupt_route, rule, self.snapshots, steps=self.steps, node_id=state.node_id
                        )
                        self.service.store.interrupt_condition_streaks(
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
            except OperationalError as exc:
                if not _database_busy(exc) or self.service.clock.now() >= state.deadline:
                    raise
                logger.warning("node.publish_retry", status=state.status, error_code="busy")
                publish(exc)
        self.states[state.node_id] = state
        if state.status in ("running", "waiting"):
            logger.info("node.published", node_id=state.node_id, status=state.status, input_total=state.input_total)

    def _publish_gated_route(
        self,
        step: Step,
        state: NodeResult,
        gating: RouteGatingInput,
    ) -> tuple[NodeResult, dict[str, PortDelivery]]:
        config = step.node.config
        assert isinstance(config, RouteNode)
        fingerprints = {
            rule.port_id: condition_fingerprint(
                config, rule, self.snapshots, steps=self.steps, node_id=step.node.node_id
            )
            for rule in config.rules
            if rule_is_stateful(rule)
        }
        published_state: NodeResult | None = None
        published_deliveries: dict[str, PortDelivery] | None = None
        active_start_ports: tuple[str, ...] = ()

        def publish(previous_error: OperationalError | None = None) -> None:
            nonlocal published_state, published_deliveries, active_start_ports
            with self.service.uow.write() as tx:
                if self.stop.is_set() or self.service._require_run(tx, self.run.run_id).status != "running":
                    raise _Interrupted
                if previous_error is not None:
                    current = self.service._require_result(tx, state.result_id)
                    if current.status in ("succeeded", "partial"):
                        published_state = current
                        return
                    if self.service.clock.now() >= state.deadline:
                        raise previous_error
                observed_at = self.service.clock.now()
                trading_day = observed_at.astimezone(BEIJING).date()
                existing_by_port = {
                    port_id: self.service.store.list_condition_history(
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
                    collapse=_collapse_by_security,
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
                    ports=_sync_ports(
                        state,
                        status,
                        deliveries_map,
                        control_route=config.flow_mode == "control",
                    ),
                )
                self.service.store.publish_node_result(
                    tx,
                    final_state,
                    tuple(batches),
                    condition_history=gated.history_updates,
                )
                active_start_ports = (
                    tuple(
                        ps.port.port_id
                        for ps in step.output_ports
                        if (ps.port.port_id == ROUTE_INCOMPUTABLE_PORT_ID and gated.incomputable)
                        or gated.by_port.get(ps.port.port_id)
                    )
                    if config.flow_mode == "control"
                    else ()
                )
                published_state = final_state
                published_deliveries = deliveries_map

        with logger.bind(node_id=state.node_id):
            try:
                publish()
            except OperationalError as exc:
                if not _database_busy(exc) or self.service.clock.now() >= state.deadline:
                    raise
                logger.warning("node.publish_retry", status=state.status, error_code="busy")
                publish(exc)
        if config.flow_mode == "control" and active_start_ports:
            scalars, order_event, unit_risk_event = self._collect_start_context(step)
            for pid in active_start_ports:
                self._start_scalars[step.node.node_id, pid] = scalars
                if order_event is not None:
                    self._start_order_events[step.node.node_id, pid] = order_event
                if unit_risk_event is not None:
                    self._start_unit_risk_events[step.node.node_id, pid] = unit_risk_event
        assert published_state is not None
        assert published_deliveries is not None
        self.states[state.node_id] = published_state
        return published_state, published_deliveries

    def _check(self, e: Evidence) -> None:
        if self.stop.is_set():
            raise _Interrupted
        if self.service.clock.now() >= e.deadline:
            raise Rejected(Problem("expired", f"本轮输入已超过{e.deadline_reason}"))

    def _output_rank_backed(self, step: Step) -> bool:
        c = step.node.config
        if isinstance(c, SortNode):
            for term in c.terms:
                if term.weight <= 0:
                    continue
                val = term.value
                if isinstance(val, ConstantValue):
                    continue
                if isinstance(val, FormulaOutputValue):
                    snap = self.snapshots[dump(val.use)]
                    dep = self.service.formulas.dependencies(snap.definition, snap.use)
                    if not (isinstance(dep, Dependencies) and dep.constant_only):
                        return True
                    continue
                return True
            return False
        if isinstance(c, (TakeNode, RouteNode, ComputeNode)) and step.inputs:
            inp = step.inputs[0]
            return self._rank_backed.get((inp.source_node_id, inp.source_port_id), False)
        return False

    def _collect_start_context(
        self, s: Step
    ) -> tuple[tuple[ComputedValue, ...], OrderEventFacts | None, UnitRiskEventFacts | None]:
        return _collect_start_context(
            s, self.states, self._start_scalars, self._start_order_events, self._start_unit_risk_events, self.event
        )

    def _execute_node(
        self,
        s: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        e: Evidence,
    ) -> NodeExecution | SourceResult:
        if isinstance(s.node.config, TriggerNode):
            return self._execute_event_trigger(s, e)
        if isinstance(s.node.config, RouteNode):
            if s.node.config.flow_mode == "control":
                scalars, order_event, unit_risk_event = self._collect_start_context(s)
                members: tuple[Member, ...] = (
                    global_control_member(scalars, order_event=order_event, unit_risk_event=unit_risk_event),
                )
                rank_backed = False
            else:
                inp = s.inputs[0]
                members = rows[inp.source_node_id, inp.source_port_id]
                scalars = ()
                order_event = None
                unit_risk_event = None
                rank_backed = self._rank_backed.get((inp.source_node_id, inp.source_port_id), True)
            routed = calculate_route(
                self.service,
                s.node.node_id,
                s.node.config,
                members,
                self.snapshots,
                cache,
                e,
                self.run.result_seconds,
                lambda: self._check(e),
                rank_data_backed=rank_backed,
            )
            self._check(e)
            if s.node.config.flow_mode == "control" and (
                routed.gating is None or not has_stateful_rules(s.node.config)
            ):
                for ps in s.output_ports:
                    pid = ps.port.port_id
                    if (pid == ROUTE_INCOMPUTABLE_PORT_ID and routed.incomputable) or routed.by_port.get(pid):
                        self._start_scalars[s.node.node_id, pid] = scalars
                        if order_event is not None:
                            self._start_order_events[s.node.node_id, pid] = order_event
                        if unit_risk_event is not None:
                            self._start_unit_risk_events[s.node.node_id, pid] = unit_risk_event
            incomputable_delivered = tuple(replace(m, trade_restricted=True) for m in routed.incomputable)
            deliveries = tuple(
                PortDelivery(
                    ROUTE_INCOMPUTABLE_PORT_ID,
                    delivered=incomputable_delivered,
                    skipped=routed.upstream_skipped,
                )
                if ps.port.port_id == ROUTE_INCOMPUTABLE_PORT_ID
                else PortDelivery(
                    ps.port.port_id,
                    delivered=routed.by_port.get(ps.port.port_id, ()),
                    skipped=routed.skipped_by_port[ps.port.port_id],
                )
                for ps in s.output_ports
            )
            status: Literal["succeeded", "partial", "not_computable"] = "partial" if routed.skipped else "succeeded"
            routed_total = len({member.subject for items in routed.by_port.values() for member in items})
            return NodeExecution(
                status,
                deliveries,
                total=routed_total,
                skipped_total=len(routed.skipped),
                gating=routed.gating,
                set_stats=routed.set_stats,
            )
        if isinstance(s.node.config, ComputeNode):
            if s.node.config.flow_mode == "control":
                scalars, order_event, unit_risk_event = self._collect_start_context(s)
                members = (global_control_member(scalars, order_event=order_event, unit_risk_event=unit_risk_event),)
                rank_backed = False
            else:
                inp = s.inputs[0]
                members = rows[inp.source_node_id, inp.source_port_id]
                order_event = None
                unit_risk_event = None
                rank_backed = self._rank_backed.get((inp.source_node_id, inp.source_port_id), True)
            comp = calculate_compute_detailed(
                self.service,
                s.node.node_id,
                s.node.name,
                s.node.config,
                members,
                self.snapshots,
                cache,
                e,
                self.run.result_seconds,
                lambda: self._check(e),
                rank_data_backed=rank_backed,
            )
            self._check(e)
            skipped = tuple(m for m in comp.members if m.problem is not None)
            result = tuple(m for m in comp.members if m.problem is None)
            if skipped and not result:
                status = "not_computable"
                problem = skipped[0].problem
            else:
                status = "partial" if skipped else "succeeded"
                problem = None
            self._start_scalars[s.node.node_id, "start"] = comp.scalar_fields
            if order_event is not None:
                self._start_order_events[s.node.node_id, "start"] = order_event
            if unit_risk_event is not None:
                self._start_unit_risk_events[s.node.node_id, "start"] = unit_risk_event
            if s.node.config.flow_mode == "control":
                return NodeExecution(
                    status,
                    (PortDelivery("start", result, skipped),),
                    problem,
                    skipped_total=len(skipped),
                    set_stats=comp.set_stats,
                )
            start_member = global_control_member(
                comp.scalar_fields, order_event=order_event, unit_risk_event=unit_risk_event
            )
            return NodeExecution(
                status,
                (
                    PortDelivery("out", result, skipped),
                    PortDelivery("start", (start_member,), ()),
                ),
                problem,
                skipped_total=len(skipped),
                set_stats=comp.set_stats,
            )
        if isinstance(s.node.config, SortNode):
            inp = s.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            sorted_res = calculate_sort(
                self.service,
                s.node.node_id,
                s.node.config,
                members,
                self.snapshots,
                cache,
                e,
                self.run.result_seconds,
                lambda: self._check(e),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            self._check(e)
            skipped = tuple(m for m in sorted_res.members if m.problem is not None)
            result = tuple(m for m in sorted_res.members if m.problem is None)
            if sorted_res.all_incomputable:
                status = "not_computable"
                problem = (
                    skipped[0].problem
                    if skipped
                    else Problem("missing_input", "排序全员不可计算", node_id=s.node.node_id)
                )
            else:
                status = "partial" if skipped else "succeeded"
                problem = None
            port_id = s.output_ports[0].port.port_id if s.output_ports else ""
            return NodeExecution(
                status,
                (PortDelivery(port_id, result, skipped),),
                problem,
                skipped_total=len(skipped),
                set_stats=sorted_res.set_stats,
            )
        if isinstance(s.node.config, WatchlistWriteNode):
            return self._execute_watchlist_write(s, rows, e)
        if isinstance(s.node.config, CancelNode):
            return self._execute_cancel(s, rows, e)
        if isinstance(s.node.config, UnitRiskNode):
            return self._execute_unit_risk(s, cache, e)
        fetched = self._execute(s, rows, cache, e)
        if isinstance(fetched, SourceResult):
            return fetched
        if isinstance(s.node.config, (SourceNode, WatchlistNode, PositionsNode, OpenOrdersNode, SecuritiesNode)):
            scalars, order_event, unit_risk_event = self._collect_start_context(s)
            if scalars or order_event is not None or unit_risk_event is not None:
                fetched = tuple(
                    replace(
                        m,
                        computed_fields=_merge_computed_values(scalars, m.computed_fields),
                        order_event=m.order_event or order_event,
                        unit_risk_event=m.unit_risk_event or unit_risk_event,
                    )
                    for m in fetched
                )
        if isinstance(s.node.config, TradeNode):
            inherit_units = s.node.config.unit_scope == "inherit"
            missing_units = (
                tuple(
                    replace(
                        m,
                        problem=Problem(
                            "missing_input",
                            "该证券无交易单元归属，无法沿用输入归属生成交易意图",
                            node_id=s.node.node_id,
                            subject=m.subject,
                        ),
                    )
                    for m in fetched
                    if m.problem is None
                    and not m.trade_restricted
                    and not m.unit_ids
                    and not m.holdings
                    and not isinstance(m.subject, PositionKey)
                )
                if inherit_units
                else ()
            )
            result = tuple(
                m
                for m in fetched
                if m.problem is None
                and not m.trade_restricted
                and (not inherit_units or bool(m.unit_ids) or bool(m.holdings) or isinstance(m.subject, PositionKey))
            )
            restricted = tuple(
                replace(
                    m,
                    problem=Problem(
                        "blocked",
                        "成员来自不可计算出口且未经有效替代判断，不得生成交易意图",
                        node_id=s.node.node_id,
                        subject=m.subject,
                    ),
                )
                for m in fetched
                if m.problem is None and m.trade_restricted
            )
            skipped = tuple(m for m in fetched if m.problem is not None) + restricted + missing_units
            if result and s.node.config.rule.pricing.mode in ("field", "formula"):
                evaluated = calculate_trade_pricing(
                    self.service,
                    s.node.node_id,
                    s.node.config,
                    result,
                    self.snapshots,
                    cache,
                    e,
                    self.run.result_seconds,
                    lambda: self._check(e),
                    rank_data_backed=(
                        self._rank_backed.get((s.inputs[0].source_node_id, s.inputs[0].source_port_id), False)
                        if s.inputs
                        else False
                    ),
                )
                for pos, ev in evaluated.items():
                    self._trade_pricing[s.node.node_id, pos] = ev
        else:
            skipped = tuple(m for m in fetched if m.problem is not None)
            result = tuple(m for m in fetched if m.problem is None)
        self._check(e)
        if skipped and not result and not isinstance(s.node.config, (SetNode, TakeNode)):
            status = "not_computable"
            problem = skipped[0].problem
        else:
            status = "partial" if skipped else "succeeded"
            problem = None
        port_id = s.output_ports[0].port.port_id if s.output_ports else ""
        return NodeExecution(
            status,
            (PortDelivery(port_id, result, skipped),),
            problem,
            skipped_total=len(skipped),
        )

    def _execute_event_trigger(self, s: Step, e: Evidence) -> NodeExecution:
        svc = self.service
        now = svc.clock.now()
        day = now.astimezone(BEIJING).date()
        evt = self.event
        if evt is None:
            raise Rejected(Problem("invalid", "事件入口缺少触发事件载荷", node_id=s.node.node_id))
        members: list[Member] = []
        if evt.watchlist_event is not None:
            we = evt.watchlist_event
            e.add(Stamp(evt.event_id, we.event_time, None, day, f"watchlist_event:{we.watchlist_id}"))
            for wm in we.members:
                computed = tuple(
                    ComputedValue(
                        source_node_id=sf.source_node_id or "",
                        source_node_name=sf.source_node_name or we.watchlist_name,
                        name=sf.name,
                        value=sf.value,
                        unit=sf.unit,
                        computed_at=sf.computed_at or wm.entered_at,
                        problem=sf.problem,
                    )
                    for sf in wm.snapshot_fields
                )
                members.append(
                    Member(
                        wm.security,
                        wm.source_ids,
                        {},
                        (),
                        wm.entry_score,
                        wm.entry_rank,
                        None,
                        None,
                        computed_fields=computed,
                        watchlist_snapshot=wm,
                    ).with_name(wm.security.name or svc.market.cached_name(wm.security))
                )
        elif evt.order_event is not None:
            oe = evt.order_event
            e.add(Stamp(evt.event_id, oe.event_time, None, day, f"order_event:{oe.order_id}"))
            with svc.uow.read() as tx:
                positions = svc.ledger.positions(tx, (oe.unit_id,))
            e.add(Stamp(identity(), now, None, day, "ledger.positions"), self.run.result_seconds)
            held = next((p for p in positions if p.position.security == oe.security), None)
            holdings: tuple[MemberHolding, ...] = ()
            shares: int = 0
            if held is not None and held.shares > 0:
                holdings = (MemberHolding(oe.unit_id, held.shares, held.sellable_shares, held.cost_price),)
                shares = held.shares
            members.append(
                Member(
                    oe.security,
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    shares,
                    holdings=holdings,
                    unit_ids=(oe.unit_id,),
                    order_event=oe,
                ).with_name(oe.security.name or svc.market.cached_name(oe.security))
            )
        elif evt.unit_risk_event is not None:
            ur = evt.unit_risk_event
            e.add(Stamp(evt.event_id, ur.event_time, None, day, f"unit_risk_event:{ur.unit_id}"))
            with svc.uow.read() as tx:
                positions = svc.ledger.positions(tx, (ur.unit_id,))
            e.add(Stamp(identity(), now, None, day, "ledger.positions"), self.run.result_seconds)
            for p in sorted(positions, key=lambda item: order_key(item.position)):
                if p.shares <= 0:
                    continue
                sec = p.position.security
                members.append(
                    Member(
                        sec,
                        (),
                        {},
                        (),
                        None,
                        None,
                        None,
                        p.shares,
                        holdings=(MemberHolding(ur.unit_id, p.shares, p.sellable_shares, p.cost_price),),
                        unit_ids=(ur.unit_id,),
                        unit_risk_event=ur,
                    ).with_name(sec.name or svc.market.cached_name(sec))
                )
            self._start_unit_risk_events[s.node.node_id, "start"] = ur
        if evt.order_event is not None:
            self._start_order_events[s.node.node_id, "start"] = evt.order_event
        ordered = tuple(members)
        return NodeExecution(
            "succeeded",
            (PortDelivery("out", ordered), PortDelivery("start", ())),
            total=len(ordered),
            skipped_total=0,
        )

    def _execute_watchlist_write(
        self,
        s: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        e: Evidence,
    ) -> NodeExecution:
        cfg = s.node.config
        assert isinstance(cfg, WatchlistWriteNode)
        svc = self.service
        if svc.watchlists is None:
            raise Rejected(Problem("unsupported", "当前工作台未装配股票池服务", node_id=s.node.node_id))
        inp = s.inputs[0]
        upstream = rows[inp.source_node_id, inp.source_port_id]
        definite = tuple(m for m in upstream if m.problem is None)
        unknown = tuple(m for m in upstream if m.problem is not None)

        if cfg.operation == "replace" and unknown:
            prob = Problem(
                "insufficient_evidence",
                f"存在 {len(unknown)} 只归属未知股票，本次覆盖失败并保留原股票池",
                node_id=s.node.node_id,
            )
            return NodeExecution(
                "failed",
                (PortDelivery("", (), unknown),),
                problem=prob,
                total=0,
                skipped_total=len(unknown),
            )

        capture_set = frozenset(name.strip() for name in cfg.capture_fields if name.strip())
        entries: list[WatchlistWriteEntry] = []
        for m in definite:
            by_name: dict[str, WatchlistSnapshotField] = {}
            for cv in m.computed_fields:
                if capture_set and cv.name not in capture_set:
                    continue
                by_name[cv.name] = WatchlistSnapshotField(
                    name=cv.name,
                    value=cv.value,
                    unit=cv.unit,
                    computed_at=cv.computed_at,
                    problem=cv.problem,
                    source_node_id=cv.source_node_id,
                    source_node_name=cv.source_node_name,
                )
            if capture_set:
                snap_fields = tuple(by_name[name] for name in cfg.capture_fields if name in by_name)
            else:
                snap_fields = tuple(by_name.values())
            entries.append(
                WatchlistWriteEntry(
                    security=m.security,
                    source_ids=m.source_ids,
                    entry_rank=m.rank,
                    entry_score=m.score,
                    snapshot_fields=snap_fields,
                )
            )
        skipped_members = tuple(
            WatchlistSkippedMember(
                security=m.security,
                problem=m.problem or Problem("missing_input", "归属未知", node_id=s.node.node_id, subject=m.subject),
            )
            for m in unknown
        )
        now = svc.clock.now()
        origin = WatchlistWriteOrigin(
            workflow_id=self.run.workflow_id,
            entry_id=self.run.entry_id,
            node_id=s.node.node_id,
            run_id=self.run.run_id,
            chain_id=self.run.chain_id or f"run:{self.run.run_id}",
            chain_path=self.run.chain_path or (f"{self.run.workflow_id}:{self.run.entry_id}",),
        )
        diff = svc.watchlists.write_from_workflow(
            cfg.watchlist_id,
            cfg.operation,
            entries,
            update_existing=cfg.update_existing,
            skipped=skipped_members,
            now=now,
            deadline=e.deadline,
            origin=origin,
        )
        day = now.astimezone(BEIJING).date()
        e.add(Stamp(identity(), now, None, day, f"watchlist:{cfg.watchlist_id}"))
        if unknown and not definite:
            status: Literal["succeeded", "partial", "not_computable", "failed"] = "not_computable"
            prob = unknown[0].problem
        elif unknown:
            status = "partial"
            prob = None
        else:
            status = "succeeded"
            prob = None
        return NodeExecution(
            status,
            (PortDelivery("", definite, unknown),),
            problem=prob,
            total=len(definite),
            skipped_total=len(unknown),
            watchlist_diff=diff,
        )

    def _execute_cancel(
        self,
        s: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        e: Evidence,
    ) -> NodeExecution:
        svc, r = self.service, self.run
        cfg = s.node.config
        assert isinstance(cfg, CancelNode)
        inp = s.inputs[0]
        incoming = rows[inp.source_node_id, inp.source_port_id]
        inherit_units = cfg.unit_scope == "inherit"
        now = svc.clock.now()
        if now >= e.deadline:
            raise Rejected(Problem("expired", f"撤单前结果已过期（{e.deadline_reason}）"))

        valid_members: list[Member] = []
        skipped: list[Member] = []
        for m in incoming:
            if m.problem is not None:
                skipped.append(m)
            elif m.trade_restricted:
                skipped.append(
                    replace(
                        m,
                        problem=Problem(
                            "blocked",
                            "成员来自不可计算出口且未经有效替代判断，不得执行撤单",
                            node_id=s.node.node_id,
                            subject=m.subject,
                        ),
                    )
                )
            elif inherit_units and not (
                m.unit_ids or m.holdings or m.open_orders or isinstance(m.subject, PositionKey)
            ):
                skipped.append(
                    replace(
                        m,
                        problem=Problem(
                            "missing_input",
                            "该证券无交易单元归属，无法沿用输入归属执行撤单",
                            node_id=s.node.node_id,
                            subject=m.subject,
                        ),
                    )
                )
            else:
                valid_members.append(m)

        if not valid_members:
            self._check(e)
            status: ResultStatus = "not_computable" if skipped else "succeeded"
            return NodeExecution(
                status,
                (PortDelivery("", (), tuple(skipped)),),
                skipped[0].problem if skipped else None,
                skipped_total=len(skipped),
            )

        member_target_units: dict[Security, tuple[str, ...]] = {}
        all_unit_ids: list[str] = []
        for m in valid_members:
            if inherit_units:
                uids = (
                    m.unit_ids
                    or tuple(dict.fromkeys([*(o.unit_id for o in m.open_orders), *(h.unit_id for h in m.holdings)]))
                    or ((m.subject.unit_id,) if isinstance(m.subject, PositionKey) else ())
                )
            else:
                uids = cfg.unit_ids
            member_target_units[m.security] = uids
            for uid in uids:
                if uid not in all_unit_ids:
                    all_unit_ids.append(uid)

        with svc.uow.read() as tx:
            active = svc.store.is_run_active(tx, r.run_id)
            if not active:
                raise _Interrupted
            perms = SubmissionGate(svc.store).require_planning(tx, r.workflow_id, r.run_id, now)
            units = {u.unit_id: u for u in svc.ledger.units(tx, tuple(all_unit_ids))}
            active_cycles = {u.unit_id: u.cycle_id for u in units.values()}
            open_orders = svc.execution.open_orders_in_tx(
                tx,
                unit_ids=tuple(units),
                workflow_id=r.workflow_id if cfg.scope == "current_workflow" else None,
                side=cfg.side,
                active_cycles=active_cycles,
            )
        if self.stop.is_set():
            raise _Interrupted

        actions_by_sec: dict[Security, list[MemberCancelAction]] = {}
        for o in open_orders:
            target_uids = member_target_units.get(o.security)
            if not target_uids or o.unit_id not in target_uids:
                continue
            wait_s = max(0.0, (now - o.submitted_at).total_seconds())
            outcome: CancelActionOutcome
            reason: str | None = None
            if not perms.allows(o.environment):
                outcome = "preview"
                reason = "目标环境交易许可关闭，仅供预览"
            elif o.cancel_state in ("requested", "unknown", "confirmed"):
                outcome = "already_requested"
                reason = "原单已申请撤单或等待确认"
            else:
                cancel_key = f"wf-cancel:{r.run_id}:{s.node.node_id}:{o.order_id}"
                try:
                    updated_order = svc.execution.cancel_order(o.order_id, cancel_key)
                except Rejected as exc:
                    outcome = "rejected"
                    reason = exc.problem.message
                else:
                    if updated_order.cancel_state == "confirmed":
                        outcome = "confirmed"
                    elif updated_order.cancel_state == "requested":
                        outcome = "requested"
                    elif updated_order.cancel_state == "rejected":
                        outcome = "rejected"
                        reason = "终端拒绝撤单"
                    else:
                        outcome = "unknown"
                        reason = "撤单结果未知，继续核对"
            actions_by_sec.setdefault(o.security, []).append(
                MemberCancelAction(
                    order_id=o.order_id,
                    plan_id=o.plan_id,
                    workflow_id=o.workflow_id,
                    source_node_id=o.source_node_id,
                    unit_id=o.unit_id,
                    environment=o.environment,
                    side=o.side,
                    order_price=o.order_price,
                    order_shares=o.order_shares,
                    filled_shares=o.filled_shares,
                    remaining_shares=o.remaining_shares,
                    wait_seconds=wait_s,
                    outcome=outcome,
                    reason=reason,
                )
            )

        day = self.run.started_at.astimezone(BEIJING).date()
        e.add(Stamp(identity(), now, None, day, "execution.cancel"), self.run.result_seconds)
        delivered = tuple(replace(m, cancel_actions=tuple(actions_by_sec.get(m.security, ()))) for m in valid_members)
        self._check(e)
        return NodeExecution(
            "partial" if skipped else "succeeded",
            (PortDelivery("", delivered, tuple(skipped)),),
            None,
            skipped_total=len(skipped),
        )

    def _execute_unit_risk(self, s: Step, cache: RoundCache, e: Evidence) -> NodeExecution:
        svc, r = self.service, self.run
        cfg = s.node.config
        assert isinstance(cfg, UnitRiskNode)
        scalars, order_event, unit_risk_event = self._collect_start_context(s)
        cap, cap_problem = evaluate_unit_risk_cap(
            svc,
            s.node.node_id,
            cfg,
            scalars,
            self.snapshots,
            cache,
            e,
            self.run.result_seconds,
            lambda: self._check(e),
            order_event=order_event,
            unit_risk_event=unit_risk_event,
        )
        self._check(e)
        now = svc.clock.now()
        today = now.astimezone(BEIJING).date()
        with svc.uow.read() as tx:
            units_by_id = {u.unit_id: u for u in svc.ledger.units(tx, cfg.unit_ids)}
        if cap_problem is not None:
            self._error_risk_units.update(cfg.unit_ids)
            err_actions = tuple(
                UnitRiskAction(
                    node_id=s.node.node_id,
                    unit_id=uid,
                    environment=units_by_id[uid].environment if uid in units_by_id else "live",
                    outcome="error",
                    trading_mode=cfg.trading_mode,
                    total_position_pct=None,
                    validity=cfg.validity,
                    previous_effective_mode=units_by_id[uid].effective_trading_mode if uid in units_by_id else None,
                    previous_effective_cap=units_by_id[uid].effective_total_position_pct
                    if uid in units_by_id
                    else None,
                    effective_trading_mode=units_by_id[uid].effective_trading_mode if uid in units_by_id else None,
                    effective_total_position_pct=units_by_id[uid].effective_total_position_pct
                    if uid in units_by_id
                    else None,
                    authorized=False,
                    reason=cap_problem.message,
                    label=cfg.label,
                )
                for uid in cfg.unit_ids
            )
            return NodeExecution(
                "not_computable",
                (PortDelivery("", ()),),
                problem=cap_problem,
                total=0,
                skipped_total=len(err_actions),
                unit_risk_actions=err_actions,
            )

        provisional: list[UnitRiskAction] = []
        for uid in cfg.unit_ids:
            unit = units_by_id.get(uid)
            if unit is None:
                self._error_risk_units.add(uid)
                provisional.append(
                    UnitRiskAction(
                        node_id=s.node.node_id,
                        unit_id=uid,
                        environment="live",
                        outcome="error",
                        trading_mode=cfg.trading_mode,
                        total_position_pct=cap,
                        validity=cfg.validity,
                        reason="目标交易单元不存在",
                        label=cfg.label,
                    )
                )
                continue
            self._pending_risk_candidates.setdefault(uid, []).append(
                UnitRiskConstraint(
                    unit_id=uid,
                    workflow_id=r.workflow_id,
                    entry_id=r.entry_id,
                    trading_mode=cfg.trading_mode,
                    total_position_pct=cap,
                    validity=cfg.validity,
                    trading_date=today,
                    run_id=r.run_id,
                    updated_at=now,
                    label=cfg.label,
                )
            )
            provisional.append(
                UnitRiskAction(
                    node_id=s.node.node_id,
                    unit_id=uid,
                    environment=unit.environment,
                    outcome="preview",
                    trading_mode=cfg.trading_mode,
                    total_position_pct=cap,
                    validity=cfg.validity,
                    previous_effective_mode=unit.effective_trading_mode,
                    previous_effective_cap=unit.effective_total_position_pct,
                    effective_trading_mode=unit.effective_trading_mode,
                    effective_total_position_pct=unit.effective_total_position_pct,
                    label=cfg.label,
                )
            )
        self._pending_risk_node_actions[s.node.node_id] = provisional
        e.add(Stamp(identity(), now, None, today, "workflow.unit_risk"), self.run.result_seconds)
        err_count = sum(1 for a in provisional if a.outcome == "error")
        status: Literal["succeeded", "partial", "not_computable"] = (
            "not_computable" if err_count == len(provisional) else "partial" if err_count else "succeeded"
        )
        return NodeExecution(
            status,
            (PortDelivery("", ()),),
            total=len(provisional) - err_count,
            skipped_total=err_count,
            unit_risk_actions=tuple(provisional),
        )

    def _commit_pending_unit_risk_constraints(self, *, abort_reason: str | None = None) -> None:
        svc, r = self.service, self.run
        if not self._pending_risk_node_actions:
            return
        now = svc.clock.now()
        merged_by_unit: dict[str, UnitRiskConstraint] = (
            {}
            if abort_reason is not None
            else {
                uid: merge_unit_risk_constraints(items)
                for uid, items in self._pending_risk_candidates.items()
                if uid not in self._error_risk_units and items
            }
        )
        transitions: dict[str, tuple[Any, Any]] = {}
        committed_changes: list[UnitRiskChange] = []
        final_outcome_by_unit: dict[str, tuple[Literal["applied", "preview", "locked", "error"], bool, str | None]] = {}
        deferred_problem: Problem | None = None
        with svc.uow.write() as tx:
            if self.stop.is_set() or not svc.store.is_run_active(tx, r.run_id):
                raise _Interrupted
            units = {u.unit_id: u for u in svc.ledger.units(tx, tuple(self._pending_risk_candidates))}
            if abort_reason is not None:
                for uid in self._pending_risk_candidates:
                    final_outcome_by_unit[uid] = ("error", False, abort_reason)
                perms = None
            else:
                try:
                    perms = SubmissionGate(svc.store).require_planning(tx, r.workflow_id, r.run_id, now)
                except Rejected as exc:
                    if exc.problem.code not in _DEFERRED_CONTROL_REJECTIONS:
                        raise
                    deferred_problem = replace(exc.problem, workflow_id=r.workflow_id)
                    perms = None

            to_apply: dict[str, UnitRiskConstraint] = {}
            targets = svc.current_unit_risk_targets(tx, r.workflow_id, r.entry_id) if perms is not None else frozenset()
            for uid, merged in merged_by_unit.items():
                unit = units.get(uid)
                if unit is None:
                    final_outcome_by_unit[uid] = ("error", False, "目标交易单元不存在")
                    continue
                if perms is None:
                    msg = deferred_problem.message if deferred_problem is not None else "当前入口暂不可写入风控约束"
                    final_outcome_by_unit[uid] = ("preview", False, msg)
                    continue
                if uid not in targets:
                    final_outcome_by_unit[uid] = ("preview", False, "最新修订已移除该入口的控仓目标")
                    continue
                if not perms.allows(unit.environment):
                    env_name = "实盘" if unit.environment == "live" else "模拟"
                    final_outcome_by_unit[uid] = ("preview", False, f"入口未开启{env_name}交易许可，仅供预览")
                    continue
                to_apply[uid] = merged

            if to_apply:
                transitions = svc.ledger.apply_entry_unit_risk_constraints_in_tx(
                    tx,
                    workflow_id=r.workflow_id,
                    entry_id=r.entry_id,
                    run_id=r.run_id,
                    constraints=to_apply,
                    out_changes=committed_changes,
                )
                for uid in to_apply:
                    _, updated = transitions[uid]
                    if updated.manual_override is not None and updated.manual_override.locked_today:
                        final_outcome_by_unit[uid] = (
                            "locked",
                            True,
                            "人工锁定生效，未覆盖人工设定；已记录最新约束供解除锁定后生效",
                        )
                    else:
                        final_outcome_by_unit[uid] = ("applied", True, None)

            for node_id, actions in self._pending_risk_node_actions.items():
                updated_actions: list[UnitRiskAction] = []
                for action in actions:
                    uid = action.unit_id
                    if action.outcome == "error":
                        updated_actions.append(action)
                        continue
                    if uid in self._error_risk_units:
                        updated_actions.append(
                            replace(action, outcome="error", reason="同轮另有控仓节点针对该单元求值失败，已保留原约束")
                        )
                        continue
                    outcome, authorized, reason = final_outcome_by_unit.get(uid, ("preview", False, None))
                    if uid in transitions:
                        prev_u, next_u = transitions[uid]
                        updated_actions.append(
                            replace(
                                action,
                                outcome=outcome,
                                authorized=authorized,
                                reason=reason,
                                previous_effective_mode=prev_u.effective_trading_mode,
                                previous_effective_cap=prev_u.effective_total_position_pct,
                                effective_trading_mode=next_u.effective_trading_mode,
                                effective_total_position_pct=next_u.effective_total_position_pct,
                            )
                        )
                    else:
                        cur = units.get(uid)
                        updated_actions.append(
                            replace(
                                action,
                                outcome=outcome,
                                authorized=authorized,
                                reason=reason,
                                previous_effective_mode=cur.effective_trading_mode
                                if cur
                                else action.previous_effective_mode,
                                previous_effective_cap=cur.effective_total_position_pct
                                if cur
                                else action.previous_effective_cap,
                                effective_trading_mode=cur.effective_trading_mode
                                if cur
                                else action.effective_trading_mode,
                                effective_total_position_pct=cur.effective_total_position_pct
                                if cur
                                else action.effective_total_position_pct,
                            )
                        )
                next_state = replace(
                    self.states[node_id],
                    unit_risk_actions=tuple(updated_actions),
                    submission_problem=deferred_problem,
                )
                svc.store.publish_node_result(tx, next_state, ())
                self.states[node_id] = next_state
        svc.ledger.emit_unit_risk_changes(committed_changes)

    def _apply_source_fetch_deadline(self, node_id: str, evidence: Evidence) -> tuple[datetime, str]:
        result_bound = (evidence.deadline, evidence.deadline_reason)
        if node_id in self.source_deadlines:
            evidence.deadline, evidence.deadline_reason = self.source_deadlines[node_id]
        return result_bound

    def _execute(
        self, s: Step, rows: dict[tuple[str, str], tuple[Member, ...]], cache: RoundCache, e: Evidence
    ) -> tuple[Member, ...] | SourceResult:
        svc = self.service
        c = s.node.config
        now = svc.clock.now()
        day = self.run.started_at.astimezone(BEIJING).date()
        if isinstance(c, (SourceNode, PositionsNode)):
            trading = svc.market.trading_day(day)
            if trading != "open":
                raise Rejected(
                    Problem(
                        "read_failed" if trading == "unknown" else "blocked",
                        "无法确认本次交易日" if trading == "unknown" else "今日不是交易日",
                    )
                )
        if isinstance(c, SecuritiesNode):
            e.add(Stamp(identity(), now, None, day, "workflow.securities"))
            return tuple(
                Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or svc.market.cached_name(sec))
                for sec in sorted(c.securities, key=order_key)
            )
        if isinstance(c, WatchlistNode):
            if svc.watchlists is None:
                raise Rejected(Problem("unsupported", "当前工作台未装配股票池服务", node_id=s.node.node_id))
            _, members = svc.watchlists.read_members(c.watchlist_id, now=now)
            e.add(Stamp(identity(), now, None, day, f"watchlist:{c.watchlist_id}"))
            return tuple(
                Member(
                    wm.security,
                    wm.source_ids,
                    {},
                    (),
                    None,
                    None,
                    None,
                    None,
                    watchlist_snapshot=wm,
                ).with_name(wm.security.name or svc.market.cached_name(wm.security))
                for wm in members
            )
        if isinstance(c, SourceNode):
            result_deadline, result_reason = self._apply_source_fetch_deadline(s.node.node_id, e)
            if now >= e.deadline:
                raise Rejected(Problem("timeout", f"已到{e.deadline_reason}"))
            data = svc.sources.candidates(c.plugin_id, c.strategy_id, day, e.deadline)
            if data.deadline is not None and data.deadline < e.deadline:
                e.deadline = data.deadline
                e.deadline_reason = "来源发布截止"
            if svc.clock.now() >= e.deadline or data.received_at >= e.deadline:
                raise Rejected(Problem("timeout", f"来源响应晚于{e.deadline_reason}"))
            if data.status == "pending":
                self.source_deadlines[s.node.node_id] = (e.deadline, e.deadline_reason)
                return data
            assert data.snapshot_id is not None
            logger.info(
                "source.ready",
                plugin_id=data.plugin_id,
                strategy_id=c.strategy_id,
                snapshot_id=data.snapshot_id,
                output_total=len(data.members),
            )
            e.deadline = result_deadline
            e.deadline_reason = result_reason
            e.add(Stamp(data.snapshot_id, data.received_at, None, day, data.plugin_id))
            source_ref = f"{data.plugin_id}/{c.strategy_id}"
            unique_members = tuple(sorted(set(data.members), key=order_key))
            self._source_snapshots[source_ref] = frozenset(unique_members)
            return tuple(
                Member(sec, (source_ref,), {}, (), None, None, None, None, strategy_hit_count=1).with_name(
                    sec.name or svc.market.cached_name(sec)
                )
                for sec in unique_members
            )
        if isinstance(c, OpenOrdersNode):
            with svc.uow.read() as tx:
                units = svc.ledger.units(tx, c.unit_ids)
                active_cycles = {u.unit_id: u.cycle_id for u in units}
                orders = svc.execution.open_orders_in_tx(
                    tx,
                    unit_ids=c.unit_ids,
                    workflow_id=self.run.workflow_id if c.scope == "current_workflow" else None,
                    side=c.side,
                    active_cycles=active_cycles,
                )
            e.add(Stamp(identity(), now, None, day, "execution.open_orders"), self.run.result_seconds)
            by_sec_orders: dict[Security, list[MemberOpenOrder]] = {}
            order_names: dict[Security, str | None] = {}
            for o in orders:
                sec = o.security
                by_sec_orders.setdefault(sec, []).append(
                    MemberOpenOrder(
                        order_id=o.order_id,
                        plan_id=o.plan_id,
                        workflow_id=o.workflow_id,
                        source_node_id=o.source_node_id,
                        unit_id=o.unit_id,
                        environment=o.environment,
                        side=o.side,
                        order_price=o.order_price,
                        order_shares=o.order_shares,
                        filled_shares=o.filled_shares,
                        remaining_shares=o.remaining_shares,
                        status=o.status,
                        submitted_at=o.submitted_at,
                        wait_seconds=max(0.0, (now - o.submitted_at).total_seconds()),
                    )
                )
                if sec not in order_names or (not order_names[sec] and sec.name):
                    order_names[sec] = sec.name
            return tuple(
                Member(
                    replace(sec, name=order_names.get(sec)),
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    None,
                    unit_ids=tuple(sorted({item.unit_id for item in sec_orders})),
                    open_orders=tuple(sec_orders),
                ).with_name(order_names.get(sec) or svc.market.cached_name(sec))
                for sec, sec_orders in sorted(by_sec_orders.items(), key=lambda pair: order_key(pair[0]))
            )
        if isinstance(c, PositionsNode):
            with svc.uow.read() as tx:
                positions = svc.ledger.positions(tx, c.unit_ids)
            e.add(Stamp(identity(), now, None, day, "ledger.positions"), self.run.result_seconds)
            by_sec: dict[Security, list[MemberHolding]] = {}
            names: dict[Security, str | None] = {}
            for p in sorted(positions, key=lambda item: order_key(item.position)):
                sec = p.position.security
                by_sec.setdefault(sec, []).append(
                    MemberHolding(p.position.unit_id, p.shares, p.sellable_shares, p.cost_price)
                )
                if sec not in names or (not names[sec] and sec.name):
                    names[sec] = sec.name
            return tuple(
                Member(
                    replace(sec, name=names.get(sec)),
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    sum(h.shares for h in holdings),
                    holdings=tuple(holdings),
                    unit_ids=tuple(h.unit_id for h in holdings),
                ).with_name(names.get(sec) or svc.market.cached_name(sec))
                for sec, holdings in sorted(by_sec.items(), key=lambda pair: order_key(pair[0]))
            )
        if isinstance(c, SetNode):
            return combine(
                c,
                tuple((inp.target_port_id, rows[inp.source_node_id, inp.source_port_id]) for inp in s.inputs),
                source_snapshots=self._source_snapshots,
                required_sources=s.source_strategies,
            )
        inp = s.inputs[0]
        members = rows[inp.source_node_id, inp.source_port_id]
        if isinstance(c, TakeNode):
            valid = tuple(m for m in members if m.problem is None)
            return valid[: c.count] + tuple(m for m in members if m.problem is not None)
        if isinstance(c, TradeNode):
            self._trade_sizing[s.node.node_id] = evaluate_trade_sizing(
                svc,
                s.node.node_id,
                c,
                members,
                self.snapshots,
                cache,
                e,
                self.run.result_seconds,
                lambda: self._check(e),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            return members
        return members
