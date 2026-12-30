from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from time import monotonic_ns
from typing import Literal, Protocol

from tradedag_sdk.types import BEIJING, PositionKey, Problem, Rejected, Security, Side

from tradedag.advice.models import AdviceResult
from tradedag.formula.models import ConstantValue, Dependencies, FormulaOutputValue, FormulaSnapshot
from tradedag.kernel.calendar import closed_session_cutoff
from tradedag.platform.logging import logger
from tradedag.sources.models import SourceResult
from tradedag.trading.models import Intent, OpenOrderSnapshot, OrderEventFacts, Position, SubmissionPermissions, Unit
from tradedag.watchlist.models import (
    WatchlistDiff,
    WatchlistMember,
    WatchlistSkippedMember,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
)

from .condition_history import RouteGatingInput, condition_fingerprint, has_stateful_rules, rule_is_stateful
from .graph import Step, dump
from .models import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelActionOutcome,
    CancelNode,
    ComputeNode,
    ConditionEvaluation,
    Member,
    NodeResult,
    OpenOrdersNode,
    OrderScope,
    PortResult,
    PositionLimitActionRecord,
    PositionLimitDuration,
    PositionLimitNode,
    PositionLimitOperation,
    PositionsNode,
    ResultStatus,
    RouteNode,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TradeNode,
    TriggerNode,
    WatchlistEventFacts,
    WatchlistNode,
    WatchlistWriteNode,
)
from .nodes import (
    AdvicePending,
    Evidence,
    NodeEvalEnv,
    NodeExecution,
    PortDelivery,
    RoundCache,
    TradePriceEvaluation,
    build_trade_intents,
    calculate_compute_detailed,
    calculate_route,
    calculate_sort,
    evaluate_cancel_node,
    evaluate_event_trigger,
    evaluate_open_orders,
    evaluate_position_limit_node,
    evaluate_positions,
    evaluate_securities,
    evaluate_set,
    evaluate_source,
    evaluate_take,
    evaluate_trade_node,
    evaluate_watchlist,
    evaluate_watchlist_write,
    identity,
    trade_member_units,
)


class RoundInterrupted(Exception):
    """
    工作流轮次在运行期间收到中断、暂停、归档或关闭信号时抛出的内部控制异常。
    """


class RoundEnvironment(NodeEvalEnv, Protocol):
    """
    统一增量步进器 WorkflowEngine 的执行环境协议。
    实盘（LiveRoundEnv）、试运行（DryRunRoundEnv）与历史回测（BacktestRoundEnv）各自实现此协议，
    彻底消除节点求值、上游阻断传播、条件门控与批次收拢逻辑的三重复制。
    """

    workflow_id: str
    run_id: str
    entry_id: str
    result_seconds: int
    plan_seconds: int
    deadline: datetime
    trading_day_date: date
    cancel_stamp_source: str
    check_trade_deadline_before_plan: bool
    use_round_plans: bool

    def check_interrupt(self) -> None: ...

    def require_open_trading_day(self, day: date) -> None: ...

    def event_payload(self) -> tuple[str | None, WatchlistEventFacts | None, OrderEventFacts | None]: ...

    def read_source_candidates(
        self, plugin_id: str, strategy_id: str, day: date, deadline: datetime
    ) -> SourceResult: ...

    def read_watchlist_members(self, watchlist_id: str, *, now: datetime) -> tuple[WatchlistMember, ...]: ...

    def read_positions_for_units(
        self, unit_ids: tuple[str, ...], *, as_of: date | None = None
    ) -> tuple[Position, ...]: ...

    def read_units(self, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]: ...

    def list_open_orders(
        self, unit_ids: tuple[str, ...], *, workflow_id: str | None, side: Side | None
    ) -> tuple[OpenOrderSnapshot, ...]: ...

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
    ) -> tuple[WatchlistDiff, str]: ...

    def prepare_cancel_permissions(self, node_id: str, now: datetime) -> SubmissionPermissions | None: ...

    def cancel_order(
        self,
        node_id: str,
        scope: OrderScope,
        order: OpenOrderSnapshot,
        *,
        perms: SubmissionPermissions | None,
        now: datetime,
        wait_seconds: float,
    ) -> tuple[CancelActionOutcome, str | None]: ...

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
    ) -> PositionLimitActionRecord: ...

    def classify_rejected(self, step: Step, exc: Rejected) -> ResultStatus: ...

    def on_step_running(self, step: Step, state: NodeResult) -> None: ...

    def on_step_waiting(
        self,
        step: Step,
        state: NodeResult,
        outcome: SourceResult | AdviceResult,
        wait_until: datetime,
        wait_reason: str,
    ) -> tuple[NodeResult, bool]: ...

    def on_step_idle_wait(self, next_wakeup: datetime) -> None: ...

    def on_step_settled(
        self,
        step: Step,
        state: NodeResult,
        deliveries: dict[str, PortDelivery] | None,
        *,
        gating: RouteGatingInput | None,
        fingerprints: Mapping[str, str],
        interrupt_route: RouteNode | None,
    ) -> tuple[NodeResult, dict[str, PortDelivery] | None]: ...

    def on_trade_batch(self, intents: tuple[Intent, ...], *, plan_seconds: int) -> Problem | None: ...

    def on_submission_problem(self, node_id: str, state: NodeResult, problem: Problem) -> NodeResult: ...

    def on_trade_expired_before_plan(self, node_id: str, state: NodeResult) -> NodeResult: ...

    def on_round_finished(
        self,
        status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"],
        failure: Problem | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class RoundOutcome:
    """
    WorkflowEngine 单轮执行完成后的汇总结果，包含终态、全部节点状态、出口交付与工作集。
    """

    status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"]
    states: dict[str, NodeResult]
    deliveries_by_node: dict[str, tuple[PortDelivery, ...]]
    rows: dict[tuple[str, str], tuple[Member, ...]]
    failure: Problem | None = None


def input_total(step: Step, rows: Mapping[tuple[str, str], tuple[Member, ...]]) -> int:
    """
    统计进入指定步骤的有效成员总数（集合运算节点按主体去重）。
    """
    valid = (
        member.subject
        for inp in step.inputs
        for member in rows[inp.source_node_id, inp.source_port_id]
        if member.problem is None
    )
    if isinstance(step.node.config, SetNode):
        return len(set(valid))
    return sum(1 for _ in valid)


def trade_dependencies(steps: tuple[Step, ...], trades: set[str]) -> set[str]:
    """
    反向追踪全部交易节点所需的上游依赖集合，供引擎优先收拢交易路径。
    """
    required = trades.copy()
    for step in reversed(steps):
        if step.node.node_id in required:
            required.update(step.parents)
    return required


def trade_first_steps(steps: tuple[Step, ...], required: set[str]) -> list[Step]:
    """
    在保持拓扑相对次序的前提下将交易路径节点排在非交易分支之前。
    """
    return sorted(steps, key=lambda step: step.node.node_id not in required)


def next_source_read_at(wait_until: datetime, outcome: SourceResult | AdviceResult) -> datetime:
    """
    计算待就绪选股来源或仓位建议节点的下一次轮询读取时刻。
    """
    return min(wait_until, outcome.next_check_at or wait_until)


def rejudge_incomputable_delivery(delivery: PortDelivery) -> tuple[Member, ...]:
    """
    将条件分流不可计算出口的成员清除原不可计算标记并标记交易受限，供下游替代判断分支重新评估。
    """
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


def sync_ports(
    state: NodeResult,
    status: ResultStatus,
    deliveries: Mapping[str, PortDelivery] | None = None,
    *,
    input_total_override: int | None = None,
) -> tuple[PortResult, ...]:
    """
    根据节点执行状态与各出口成员交付同步生成全部输出端口的 PortResult 汇总（含命中占比）。
    """
    if not state.ports:
        return ()
    effective_input = state.input_total if input_total_override is None else input_total_override
    if deliveries is None:
        return tuple(
            replace(port, status=status, total=0, skipped_total=0, input_total=effective_input, hit_ratio=None)
            for port in state.ports
        )
    updated: list[PortResult] = []
    for port in state.ports:
        delivery = deliveries.get(port.port_id, PortDelivery(port.port_id))
        port_status: ResultStatus = (
            "not_computable" if status == "not_computable" else "partial" if delivery.skipped else "succeeded"
        )
        port_total = len(delivery.delivered)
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


def build_initial_states(
    steps: tuple[Step, ...],
    *,
    run_id: str,
    deadline: datetime,
    snapshots: Mapping[str, FormulaSnapshot],
    deadline_reason: str = "本轮最长运行期限",
) -> dict[str, NodeResult]:
    """
    为指定步骤列表构造初始 waiting 状态的 NodeResult 映射，供试运行与回测初始化复用。
    """
    from .graph import uses

    states: dict[str, NodeResult] = {}
    for s in steps:
        nid = s.node.node_id
        snap_ids = tuple(
            dict.fromkeys(snapshots[dump(u)].snapshot_id for u in uses(s.node.config) if dump(u) in snapshots)
        )
        result_id = identity()
        ports = tuple(PortResult(result_id, run_id, nid, ps.port.port_id, "waiting", 0, 0) for ps in s.output_ports)
        states[nid] = NodeResult(
            result_id=result_id,
            run_id=run_id,
            node_id=nid,
            status="waiting",
            total=0,
            deadline=deadline,
            inputs=(),
            snapshot_ids=snap_ids,
            problem=None,
            ports=ports,
            deadline_reason=deadline_reason,
        )
    return states


def _has_problem(condition: ConditionEvaluation) -> bool:
    return bool(condition.problem) or any(_has_problem(item) for item in condition.items)


@dataclass(frozen=True)
class _PublishedPlan:
    node_id: str
    outcome: NodeExecution
    evidence: Evidence

    def replay(self, step: Step, evidence: Evidence) -> NodeExecution:
        evidence.merge(self.evidence)
        if not isinstance(step.node.config, SortNode):
            return self.outcome
        delivery = self.outcome.deliveries[0]
        ranked = tuple(replace(member, sort_node_id=step.node.node_id) for member in delivery.delivered)
        return replace(self.outcome, deliveries=(replace(delivery, delivered=ranked),))


type _PlanKey = tuple[str, str, str, date, date]


class RoundPlans:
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


class WorkflowEngine:
    """
    单一增量 DAG 步进执行内核：统一驱动实盘轮次、草稿/修订试运行与历史回测。
    负责拓扑就绪判定、交易优先推进、上游阻断传播、同轮纯计划复用、全部 15 类节点求值、
    来源等待重试委派、交易批次收拢与轮次终态汇总。
    """

    def __init__(
        self,
        env: RoundEnvironment,
        steps: tuple[Step, ...],
        snapshots: Mapping[str, FormulaSnapshot],
        states: dict[str, NodeResult],
        *,
        cache: RoundCache | None = None,
    ) -> None:
        self.env = env
        self.steps = steps
        self.snapshots = snapshots
        self.states = states
        self.cache = cache if cache is not None else RoundCache()
        self._source_deadlines: dict[str, tuple[datetime, str]] = {}
        self._rank_backed: dict[tuple[str, str], bool] = {}
        self._source_snapshots: dict[str, frozenset[Security]] = {}
        self._trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation] = {}
        self._trade_sizing: dict[
            str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]
        ] = {}
        self._rows: dict[tuple[str, str], tuple[Member, ...]] = {}
        self._deliveries_by_node: dict[str, tuple[PortDelivery, ...]] = {}
        self._plans = RoundPlans(self.steps) if env.use_round_plans else None
        self._next_read: dict[str, datetime] = {}
        self._position_limits = {s.node.node_id for s in steps if isinstance(s.node.config, PositionLimitNode)}
        self._position_limit_required = trade_dependencies(steps, self._position_limits)
        self._trades = {s.node.node_id for s in steps if isinstance(s.node.config, TradeNode)}
        self._required = trade_dependencies(steps, self._trades) | self._position_limit_required
        self._remaining = sorted(
            steps,
            key=lambda step: (
                0
                if step.node.node_id in self._position_limit_required
                else 1
                if step.node.node_id in self._required
                else 2
            ),
        )
        self._outcome: RoundOutcome | None = None

    def _port_status(self, node_id: str, port_id: str) -> ResultStatus:
        state = self.states[node_id]
        for port in state.ports:
            if port.port_id == port_id:
                return port.status
        return state.status

    def _check(self, evidence: Evidence) -> None:
        self.env.check_interrupt()
        if self.env.clock.now() >= evidence.deadline:
            raise Rejected(Problem("expired", f"本轮输入已超过{evidence.deadline_reason}"))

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
                    dep = self.env.formulas.dependencies(snap.definition, snap.use)
                    if not (isinstance(dep, Dependencies) and dep.constant_only):
                        return True
                    continue
                return True
            return False
        if isinstance(c, (TakeNode, RouteNode, ComputeNode)) and step.inputs:
            inp = step.inputs[0]
            return self._rank_backed.get((inp.source_node_id, inp.source_port_id), False)
        return False

    def _route_fingerprints(self, step: Step) -> dict[str, str]:
        cfg = step.node.config
        if not isinstance(cfg, RouteNode) or not has_stateful_rules(cfg):
            return {}
        return {
            rule.port_id: condition_fingerprint(cfg, rule, self.snapshots, steps=self.steps, node_id=step.node.node_id)
            for rule in cfg.rules
            if rule_is_stateful(rule)
        }

    def _apply_source_fetch_deadline(self, node_id: str, evidence: Evidence) -> tuple[datetime, str]:
        result_bound = (evidence.deadline, evidence.deadline_reason)
        if node_id in self._source_deadlines:
            evidence.deadline, evidence.deadline_reason = self._source_deadlines[node_id]
        return result_bound

    def _execute_node(
        self,
        step: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        evidence: Evidence,
    ) -> NodeExecution | SourceResult:
        env = self.env
        c = step.node.config
        nid = step.node.node_id
        now = env.clock.now()
        day = env.trading_day_date

        if isinstance(c, TriggerNode):
            event_id, we, oe = env.event_payload()
            order_positions = env.read_positions_for_units((oe.unit_id,), as_of=day) if oe is not None else ()
            return evaluate_event_trigger(
                node_id=nid,
                event_id=event_id,
                watchlist_event=we,
                order_event=oe,
                read_order_positions=order_positions,
                market=env.market,
                evidence=evidence,
                now=now,
                day=day,
                result_seconds=env.result_seconds,
            )

        if isinstance(c, RouteNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            routed = calculate_route(
                env,
                nid,
                c,
                members,
                self.snapshots,
                self.cache,
                evidence,
                env.result_seconds,
                lambda: self._check(evidence),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            self._check(evidence)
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
                for ps in step.output_ports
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

        if isinstance(c, ComputeNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            comp = calculate_compute_detailed(
                env,
                nid,
                step.node.name,
                c,
                members,
                self.snapshots,
                self.cache,
                evidence,
                env.result_seconds,
                lambda: self._check(evidence),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            self._check(evidence)
            skipped = tuple(m for m in comp.members if m.problem is not None)
            result = tuple(m for m in comp.members if m.problem is None)
            if skipped and not result:
                status = "not_computable"
                problem: Problem | None = skipped[0].problem
            else:
                status = "partial" if skipped else "succeeded"
                problem = None
            port_id = step.output_ports[0].port.port_id if step.output_ports else ""
            return NodeExecution(
                status,
                (PortDelivery(port_id, result, skipped),),
                problem,
                skipped_total=len(skipped),
                set_stats=comp.set_stats,
            )

        if isinstance(c, SortNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            sorted_res = calculate_sort(
                env,
                nid,
                c,
                members,
                self.snapshots,
                self.cache,
                evidence,
                env.result_seconds,
                lambda: self._check(evidence),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            self._check(evidence)
            skipped = tuple(m for m in sorted_res.members if m.problem is not None)
            result = tuple(m for m in sorted_res.members if m.problem is None)
            if sorted_res.all_incomputable:
                status = "not_computable"
                problem = skipped[0].problem if skipped else Problem("missing_input", "排序全员不可计算", node_id=nid)
            else:
                status = "partial" if skipped else "succeeded"
                problem = None
            port_id = step.output_ports[0].port.port_id if step.output_ports else ""
            return NodeExecution(
                status,
                (PortDelivery(port_id, result, skipped),),
                problem,
                skipped_total=len(skipped),
                set_stats=sorted_res.set_stats,
            )

        if isinstance(c, WatchlistWriteNode):
            inp = step.inputs[0]
            return evaluate_watchlist_write(
                node_id=nid,
                config=c,
                upstream=rows[inp.source_node_id, inp.source_port_id],
                evidence=evidence,
                now=now,
                day=day,
                writer=lambda node_id_arg, wid_arg, op_arg, entries_arg, upd_arg, skip_arg, at_arg, dl_arg: (
                    env.write_watchlist(
                        node_id_arg,
                        wid_arg,
                        op_arg,
                        entries_arg,
                        update_existing=upd_arg,
                        skipped=skip_arg,
                        now=at_arg,
                        deadline=dl_arg,
                    )
                ),
            )

        if isinstance(c, CancelNode):
            if now >= evidence.deadline:
                raise Rejected(Problem("expired", f"撤单前结果已过期（{evidence.deadline_reason}）"))
            inp = step.inputs[0]
            outcome = evaluate_cancel_node(
                node_id=nid,
                workflow_id=env.workflow_id,
                config=c,
                incoming=rows[inp.source_node_id, inp.source_port_id],
                evidence=evidence,
                now=now,
                day=day,
                result_seconds=env.result_seconds,
                prepare_perms=env.prepare_cancel_permissions,
                list_open_orders=lambda uids, wf_id, side_val: env.list_open_orders(
                    uids, workflow_id=wf_id, side=side_val
                ),
                cancel_order=lambda n_id, sc, order_snap, perms_val, at_val, wait_s: env.cancel_order(
                    n_id, sc, order_snap, perms=perms_val, now=at_val, wait_seconds=wait_s
                ),
                stamp_source=env.cancel_stamp_source.format(scope=c.scope),
            )
            self._check(evidence)
            return outcome

        if isinstance(c, PositionLimitNode):
            has_in = bool(step.inputs)
            incoming = rows[step.inputs[0].source_node_id, step.inputs[0].source_port_id] if has_in else ()
            rank_backed = (
                self._rank_backed.get((step.inputs[0].source_node_id, step.inputs[0].source_port_id), True)
                if has_in
                else True
            )
            outcome = evaluate_position_limit_node(
                env,
                node_id=nid,
                config=c,
                has_in_edge=has_in,
                incoming=incoming,
                snapshots=self.snapshots,
                cache=self.cache,
                evidence=evidence,
                ttl=env.result_seconds,
                check=lambda: self._check(evidence),
                now=now,
                day=day,
                apply_limit=lambda n_id, uid, tgt, dur, op, td, at: env.apply_position_limit(
                    n_id,
                    uid,
                    target_pct=tgt,
                    duration=dur,
                    operation=op,
                    trading_date=td,
                    now=at,
                ),
                rank_data_backed=rank_backed,
            )
            self._check(evidence)
            return outcome

        if isinstance(c, TradeNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            outcome = evaluate_trade_node(
                env,
                nid,
                c,
                members,
                self.snapshots,
                self.cache,
                evidence,
                env.result_seconds,
                lambda: self._check(evidence),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
                trade_pricing=self._trade_pricing,
                trade_sizing=self._trade_sizing,
            )
            self._check(evidence)
            return outcome

        fetched = self._execute_basic(step, rows, evidence, now, day)
        if isinstance(fetched, SourceResult):
            return fetched
        skipped = tuple(m for m in fetched if m.problem is not None)
        result = tuple(m for m in fetched if m.problem is None)
        self._check(evidence)
        if skipped and not result and not isinstance(c, (SetNode, TakeNode)):
            status = "not_computable"
            problem = skipped[0].problem
        else:
            status = "partial" if skipped else "succeeded"
            problem = None
        port_id = step.output_ports[0].port.port_id if step.output_ports else ""
        return NodeExecution(
            status,
            (PortDelivery(port_id, result, skipped),),
            problem,
            skipped_total=len(skipped),
        )

    def _execute_basic(
        self,
        step: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        evidence: Evidence,
        now: datetime,
        day: date,
    ) -> tuple[Member, ...] | SourceResult:
        env = self.env
        c = step.node.config
        nid = step.node.node_id

        if isinstance(c, (SourceNode, PositionsNode)):
            env.require_open_trading_day(day)

        if isinstance(c, SecuritiesNode):
            return evaluate_securities(c, market=env.market, evidence=evidence, now=now, day=day)

        if isinstance(c, WatchlistNode):
            members = env.read_watchlist_members(c.watchlist_id, now=now)
            return evaluate_watchlist(c.watchlist_id, members, market=env.market, evidence=evidence, now=now, day=day)

        if isinstance(c, SourceNode):
            result_deadline, result_reason = self._apply_source_fetch_deadline(nid, evidence)
            if now >= evidence.deadline:
                raise Rejected(Problem("timeout", f"已到{evidence.deadline_reason}"))
            data = env.read_source_candidates(c.plugin_id, c.strategy_id, day, evidence.deadline)
            if data.deadline is not None and data.deadline < evidence.deadline:
                evidence.deadline = data.deadline
                evidence.deadline_reason = "来源发布截止"
            if env.clock.now() >= evidence.deadline or data.received_at >= evidence.deadline:
                raise Rejected(Problem("timeout", f"来源响应晚于{evidence.deadline_reason}"))
            if data.status == "pending":
                self._source_deadlines[nid] = (evidence.deadline, evidence.deadline_reason)
                return data
            logger.info(
                "source.ready",
                plugin_id=data.plugin_id,
                strategy_id=c.strategy_id,
                snapshot_id=data.snapshot_id,
                output_total=len(data.members),
            )
            evidence.deadline = result_deadline
            evidence.deadline_reason = result_reason
            return evaluate_source(
                c,
                data,
                market=env.market,
                evidence=evidence,
                day=day,
                source_snapshots=self._source_snapshots,
            )

        if isinstance(c, OpenOrdersNode):
            orders = env.list_open_orders(
                c.unit_ids,
                workflow_id=env.workflow_id if c.scope == "current_workflow" else None,
                side=c.side,
            )
            return evaluate_open_orders(
                orders,
                market=env.market,
                evidence=evidence,
                now=now,
                day=day,
                result_seconds=env.result_seconds,
            )

        if isinstance(c, PositionsNode):
            positions = env.read_positions_for_units(c.unit_ids, as_of=day)
            return evaluate_positions(
                positions,
                market=env.market,
                evidence=evidence,
                now=now,
                day=day,
                result_seconds=env.result_seconds,
            )

        if isinstance(c, SetNode):
            return evaluate_set(
                c,
                tuple((inp.target_port_id, rows[inp.source_node_id, inp.source_port_id]) for inp in step.inputs),
                source_snapshots=self._source_snapshots,
                required_sources=step.source_strategies,
            )

        inp = step.inputs[0]
        members = rows[inp.source_node_id, inp.source_port_id]
        if isinstance(c, TakeNode):
            return evaluate_take(c, members)
        return members

    def _handoff_trades(self, rows: Mapping[tuple[str, str], tuple[Member, ...]]) -> None:
        env = self.env
        intents: list[Intent] = []
        for step in self.steps:
            n = step.node
            cfg = n.config
            state = self.states[n.node_id]
            if not isinstance(cfg, TradeNode) or state.status not in ("succeeded", "partial"):
                continue
            if env.check_trade_deadline_before_plan and env.clock.now() >= state.deadline:
                expired_msg = (
                    f"收拢前结果已过期（{state.deadline_reason}）" if state.deadline_reason else "收拢前结果已过期"
                )
                expired_state = replace(
                    state, status="expired", problem=Problem("expired", expired_msg, node_id=n.node_id)
                )
                self.states[n.node_id] = env.on_trade_expired_before_plan(n.node_id, expired_state)
                continue
            valid_members = tuple(
                m for m in rows.get((n.node_id, ""), ()) if m.problem is None and not m.trade_restricted
            )
            unit_secs: dict[str, set[Security]] = {}
            for m in valid_members:
                for uid in trade_member_units(cfg, m):
                    unit_secs.setdefault(uid, set()).add(m.security)
            batch_sizes = Counter({uid: len(secs) for uid, secs in unit_secs.items()})
            evaluated = self._trade_sizing.get(n.node_id, {})
            for sequence, m in enumerate(valid_members, 1):
                intents.extend(
                    build_trade_intents(
                        n,
                        state,
                        sequence,
                        m,
                        pricing_by_pos=self._trade_pricing,
                        evaluated=evaluated,
                        batch_sizes=batch_sizes,
                    )
                )
        if not intents:
            return
        problem = env.on_trade_batch(tuple(intents), plan_seconds=env.plan_seconds)
        if problem is not None:
            for node_id in dict.fromkeys(intent.node_id for intent in intents):
                cur_state = self.states[node_id]
                self.states[node_id] = env.on_submission_problem(node_id, cur_state, problem)

    def force_timeout(self) -> RoundOutcome:
        """
        将尚未结算的当前轮次强制按 timed_out 终结并返回终态汇总结果。
        """
        if self._outcome is not None:
            return self._outcome
        self.env.on_round_finished("timed_out")
        self._outcome = RoundOutcome("timed_out", self.states, self._deliveries_by_node, self._rows)
        return self._outcome

    def step_until_wait(self) -> datetime | RoundOutcome:
        """
        从当前进度继续推进所有就绪节点；若全部剩余节点仅在等待来源重试，则返回下一次唤醒时刻而不休眠。
        """
        if self._outcome is not None:
            return self._outcome
        env = self.env
        rows = self._rows
        deliveries_by_node = self._deliveries_by_node
        plans = self._plans
        next_read = self._next_read
        trades = self._trades
        required = self._required
        remaining = self._remaining
        active_node: str | None = None
        phase = "节点执行"
        started = monotonic_ns()
        state: NodeResult | None = None
        try:
            while remaining:
                env.check_interrupt()
                now = env.clock.now()
                if now >= env.deadline:
                    env.on_round_finished("timed_out")
                    self._outcome = RoundOutcome("timed_out", self.states, deliveries_by_node, rows)
                    return self._outcome
                progress = False
                remaining_ids = {s.node.node_id for s in remaining}
                for step in remaining.copy():
                    nid = step.node.node_id
                    if (
                        self._position_limits
                        and nid not in self._position_limit_required
                        and not isinstance(step.node.config, SourceNode)
                    ):
                        continue
                    if trades and nid not in required:
                        break
                    if any(i in remaining_ids for i in step.parents):
                        continue
                    if nid in next_read and now < next_read[nid]:
                        continue
                    parent_bounds = [
                        (env.deadline, "本轮最长运行期限"),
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
                    deliveries_by_port: dict[str, PortDelivery] | None = None
                    plan_key = None
                    outcome: NodeExecution | SourceResult | AdviceResult | None = None

                    if not step.node.enabled:
                        state = replace(
                            state,
                            status="disabled",
                            total=0,
                            skipped_total=0,
                            problem=None,
                            ports=sync_ports(state, "disabled"),
                        )
                    elif any(
                        self._port_status(inp.source_node_id, inp.source_port_id) not in ("succeeded", "partial")
                        for inp in step.inputs
                    ):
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
                            ports=sync_ports(state, "blocked"),
                        )
                    else:
                        try:
                            state = replace(state, input_total=input_total(step, rows))
                            self._check(evidence)
                            running_deadline, running_reason = self._source_deadlines.get(
                                nid, (evidence.deadline, evidence.deadline_reason)
                            )
                            running_state = replace(
                                state,
                                status="running",
                                deadline=running_deadline,
                                deadline_reason=running_reason,
                                inputs=tuple(evidence.stamps.values()),
                                ports=sync_ports(state, "running"),
                            )
                            env.on_step_running(step, running_state)
                            self.states[nid] = running_state
                            phase = "节点计算"
                            plan_key = plans.key(step, env.clock.now()) if plans is not None else None
                            shared = (
                                plans.published.get(plan_key) if plans is not None and plan_key is not None else None
                            )
                            if shared is not None:
                                outcome = shared.replay(step, evidence)
                            else:
                                if not isinstance(step.node.config, SourceNode) and nid in self._source_deadlines:
                                    wait_dl, wait_rsn = self._source_deadlines[nid]
                                    if env.clock.now() >= wait_dl:
                                        raise Rejected(Problem("timeout", f"已到{wait_rsn}"))
                                try:
                                    with logger.bind(node_id=nid):
                                        outcome = self._execute_node(step, rows, evidence)
                                except AdvicePending as pending:
                                    self._source_deadlines[nid] = (pending.wait_deadline, pending.wait_reason)
                                    outcome = pending.result
                            if isinstance(outcome, (SourceResult, AdviceResult)):
                                wait_until, wait_reason = self._source_deadlines[nid]
                                phase = "等待状态写入"
                                waiting_state = replace(
                                    state,
                                    status="waiting",
                                    total=0,
                                    skipped_total=0,
                                    deadline=wait_until,
                                    deadline_reason=wait_reason,
                                    inputs=tuple(evidence.stamps.values()),
                                    problem=outcome.problem,
                                    ports=sync_ports(state, "waiting"),
                                )
                                updated_waiting, keep_waiting = env.on_step_waiting(
                                    step, waiting_state, outcome, wait_until, wait_reason
                                )
                                self.states[nid] = updated_waiting
                                active_node = None
                                if keep_waiting:
                                    next_read[nid] = next_source_read_at(wait_until, outcome)
                                    continue
                                self._source_deadlines.pop(nid, None)
                                remaining.remove(step)
                                remaining_ids.discard(nid)
                                self._position_limits.discard(nid)
                                if nid in trades:
                                    trades.remove(nid)
                                    if not trades and env.clock.now() < env.deadline:
                                        self._handoff_trades(rows)
                                progress = True
                                continue
                            self._source_deadlines.pop(nid, None)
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
                                if outcome.total is not None:
                                    total = outcome.total
                                if outcome.skipped_total is not None:
                                    skipped_total = outcome.skipped_total
                                effective_input = total + skipped_total if not step.inputs else state.input_total
                                next_ports = sync_ports(
                                    state, outcome.status, deliveries_by_port, input_total_override=effective_input
                                )
                            else:
                                delivery = deliveries_by_port.get("", PortDelivery(""))
                                deliveries_by_port[""] = delivery
                                total = len(delivery.delivered)
                                skipped_total = (
                                    outcome.skipped_total
                                    if outcome.skipped_total is not None
                                    else len(delivery.skipped)
                                )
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
                                position_limit_actions=outcome.position_limit_actions,
                            )
                        except Rejected as exc:
                            p = replace(exc.problem, workflow_id=env.workflow_id, node_id=nid)
                            err_status = env.classify_rejected(step, exc)
                            state = replace(
                                state,
                                status=err_status,
                                total=0,
                                skipped_total=0,
                                problem=p,
                                ports=sync_ports(state, err_status),
                            )
                            deliveries_by_port = None

                    state = replace(
                        state,
                        deadline=evidence.deadline,
                        deadline_reason=evidence.deadline_reason,
                        inputs=tuple(evidence.stamps.values()),
                    )
                    phase = "节点结果写入"
                    gating = (
                        outcome.gating
                        if isinstance(step.node.config, RouteNode)
                        and isinstance(outcome, NodeExecution)
                        and outcome.gating is not None
                        and has_stateful_rules(step.node.config)
                        and state.status in ("succeeded", "partial")
                        else None
                    )
                    interrupt_route = (
                        step.node.config
                        if isinstance(step.node.config, RouteNode)
                        and has_stateful_rules(step.node.config)
                        and state.status not in ("succeeded", "partial", "disabled")
                        else None
                    )
                    fingerprints = (
                        self._route_fingerprints(step) if (gating is not None or interrupt_route is not None) else {}
                    )
                    settled_state, settled_deliveries = env.on_step_settled(
                        step,
                        state,
                        deliveries_by_port,
                        gating=gating,
                        fingerprints=fingerprints,
                        interrupt_route=interrupt_route,
                    )
                    self.states[nid] = settled_state
                    report = logger.warning if settled_state.problem else logger.info
                    report(
                        "node.finished",
                        node_id=nid,
                        status=settled_state.status,
                        input_total=settled_state.input_total,
                        output_total=settled_state.total,
                        skipped_total=settled_state.skipped_total,
                        ports={port.port_id: port.total for port in settled_state.ports},
                        error_code=settled_state.problem.code if settled_state.problem else None,
                        duration_ms=(monotonic_ns() - started) // 1_000_000,
                    )
                    active_node = None
                    if settled_state.status in ("succeeded", "partial") and settled_deliveries is not None:
                        if plans is not None and plan_key is not None and isinstance(outcome, NodeExecution):
                            plans.record(plan_key, step, outcome, evidence)
                        if step.output_ports:
                            ordered_deliveries: list[PortDelivery] = []
                            node_rank_backed = self._output_rank_backed(step)
                            for port_state in step.output_ports:
                                pid = port_state.port.port_id
                                delivery = settled_deliveries[pid]
                                ordered_deliveries.append(delivery)
                                self._rank_backed[nid, pid] = node_rank_backed
                                if isinstance(step.node.config, RouteNode) and pid == ROUTE_INCOMPUTABLE_PORT_ID:
                                    rows[nid, pid] = rejudge_incomputable_delivery(delivery)
                                else:
                                    rows[nid, pid] = delivery.delivered + delivery.skipped
                            deliveries_by_node[nid] = tuple(ordered_deliveries)
                        else:
                            delivery = settled_deliveries[""]
                            rows[nid, ""] = delivery.delivered + delivery.skipped
                            deliveries_by_node[nid] = (delivery,)
                    elif settled_deliveries is not None:
                        deliveries_by_node[nid] = tuple(settled_deliveries.values())

                    remaining.remove(step)
                    remaining_ids.discard(nid)
                    if nid in self._position_limits:
                        self._position_limits.discard(nid)
                        self.cache.invalidate_units()
                        if plans is not None:
                            plans.published.clear()
                            plans.origins.clear()
                    if nid in trades:
                        trades.remove(nid)
                        if not trades and env.clock.now() < env.deadline:
                            self._handoff_trades(rows)
                    progress = True

                if remaining and not progress:
                    waiting_times = [t for k, t in next_read.items() if self.states[k].status == "waiting"]
                    if not waiting_times:
                        break
                    return min([env.deadline, *waiting_times])

            if env.clock.now() >= env.deadline:
                env.on_round_finished("timed_out")
                self._outcome = RoundOutcome("timed_out", self.states, deliveries_by_node, rows)
                return self._outcome
            statuses = {s.status for s in self.states.values()}
            final_status: Literal["succeeded", "partial", "failed"] = (
                "succeeded"
                if statuses == {"succeeded"} or not statuses
                else "partial"
                if statuses & {"succeeded", "partial"}
                else "failed"
            )
            env.on_round_finished(final_status)
            self._outcome = RoundOutcome(final_status, self.states, deliveries_by_node, rows)
            return self._outcome
        except RoundInterrupted:
            env.on_round_finished("interrupted")
            self._outcome = RoundOutcome("interrupted", self.states, deliveries_by_node, rows)
            return self._outcome
        except Exception as exc:
            failure: Problem | None = None
            if active_node is not None:
                current = self.states[active_node]
                busy = getattr(exc, "sqlite_errorcode", 0) & 255 in (5, 6)
                logger.exception(
                    "node.failed",
                    node_id=active_node,
                    phase=phase,
                    input_total=state.input_total if state is not None else 0,
                    error_code="busy" if busy else None,
                    duration_ms=(monotonic_ns() - started) // 1_000_000,
                )
                message = f"{phase}失败"
                if busy:
                    message += "，数据库被锁定"
                if current.input_total:
                    message += f"，已接收 {current.input_total} 个有效输入成员"
                failure = Problem("busy" if busy else "blocked", message, env.workflow_id, node_id=active_node)
            env.on_round_finished("failed", failure)
            raise

    def run(self) -> RoundOutcome:
        """
        驱动当前轮次按依赖增量步进直至全部节点结算、超时、中断或失败。
        """
        while True:
            result = self.step_until_wait()
            if isinstance(result, RoundOutcome):
                return result
            self.env.on_step_idle_wait(result)


__all__ = [
    "RoundEnvironment",
    "RoundInterrupted",
    "RoundOutcome",
    "RoundPlans",
    "WorkflowEngine",
    "build_initial_states",
    "input_total",
    "next_source_read_at",
    "rejudge_incomputable_delivery",
    "sync_ports",
    "trade_dependencies",
    "trade_first_steps",
]
