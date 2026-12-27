from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from contracts.backtest import ReplayCancelRecord
from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security
from contracts.data import Stamp
from contracts.execution import Batch, Intent, Order, OrderActions, Plan, PlanningSkip
from contracts.formulas import FormulaSnapshot
from contracts.sources import SourceResult
from contracts.trace import TracePlanningSkip
from contracts.watchlists import WatchlistDiff, WatchlistSkippedMember, WatchlistSnapshotField
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelNode,
    ComputedValue,
    ComputeNode,
    ConditionHistoryRecord,
    Graph,
    Member,
    MemberCancelAction,
    MemberHolding,
    MemberOpenOrder,
    NodeResult,
    OpenOrdersNode,
    OrderEventFacts,
    PortResult,
    PositionsNode,
    ResultStatus,
    RouteNode,
    SecuritiesNode,
    SetNode,
    SetStatSummary,
    SortNode,
    SourceNode,
    TakeNode,
    TradeNode,
    TriggerNode,
    WatchlistEventFacts,
    WatchlistNode,
    WatchlistWriteNode,
)
from execution_rules.planning import PLANNED_REASON
from execution_rules.rules import initial_waiting_reason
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
    trade_member_units,
)
from scheduler.collections import combine, order_key
from scheduler.condition_history import (
    apply_route_gating,
    condition_fingerprint,
    has_stateful_rules,
    rule_is_stateful,
)
from scheduler.graph import Step
from scheduler.runner import PortDelivery, _trade_intents
from scheduler.store import identity
from scheduler.watchlists import WatchlistWriteEntry, WatchlistWriteOrigin

from .config import _node_display_name

if TYPE_CHECKING:
    from scheduler.commands import WorkflowCommands

    from .sandbox import BacktestSandbox


class _SandboxStepExecutorMixin:
    @staticmethod
    def _upstream_blocked_reason(step: Step, states: Mapping[str, NodeResult]) -> Problem | None:
        for inp in step.inputs:
            up = states[inp.source_node_id]
            port_status = next((p.status for p in up.ports if p.port_id == inp.source_port_id), up.status)
            if port_status not in ("succeeded", "partial"):
                return Problem(
                    "blocked",
                    f"上游节点 {inp.source_node_id} 未产出有效结果（{port_status}）",
                    node_id=step.node.node_id,
                )
        return None

    def _get_route_history(
        self: BacktestSandbox,
        workflow_id: str,
        node_id: str,
        port_id: str,
        fingerprint: str,
        trading_day: date,
    ) -> dict[tuple[str, Security], ConditionHistoryRecord]:
        key = (workflow_id, node_id, port_id, fingerprint, trading_day)
        return self._condition_history.setdefault(key, {})

    def _interrupt_sandbox_route(
        self: BacktestSandbox,
        workflow_id: str,
        node_id: str,
        config: RouteNode,
        steps: tuple[Step, ...],
        snapshots: Mapping[str, FormulaSnapshot],
        observed_at: datetime,
    ) -> None:
        trading_day = observed_at.astimezone(BEIJING).date()
        for rule in config.rules:
            if not rule_is_stateful(rule):
                continue
            fp = condition_fingerprint(config, rule, snapshots, steps=steps, node_id=node_id)
            hist_map = self._get_route_history(workflow_id, node_id, rule.port_id, fp, trading_day)
            for k, prev in list(hist_map.items()):
                hist_map[k] = replace(
                    prev,
                    streak_count=0,
                    streak_started_at=None,
                    last_status="interrupted",
                    last_observed_at=observed_at,
                )

    def _execute_step(
        self: BacktestSandbox,
        *,
        svc: WorkflowCommands,
        workflow_id: str,
        entry_id: str,
        run_id: str,
        chain_id: str,
        chain_path: tuple[str, ...],
        entry_cfg: TriggerNode,
        all_steps: tuple[Step, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        trading_date: date,
        snapshots: dict[str, FormulaSnapshot],
        rank_backed: Mapping[tuple[str, str], bool],
        source_snapshots: dict[str, frozenset[Security]],
        trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation],
        trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]],
        round_watchlist_diffs: list[WatchlistDiff],
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
        round_cancels: list[ReplayCancelRecord],
        order_event: OrderEventFacts | None,
        watchlist_event: WatchlistEventFacts | None,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...] | None]:
        c = step.node.config

        def check_deadline() -> None:
            if self.clock.now() >= evidence.deadline:
                raise Rejected(Problem("expired", f"已超过{evidence.deadline_reason}"))

        if isinstance(c, TriggerNode):
            return self._run_event_trigger_step(
                step=step,
                state=state,
                evidence=evidence,
                virtual_now=virtual_now,
                trading_date=trading_date,
                result_seconds=entry_cfg.result_seconds,
                order_event=order_event,
                watchlist_event=watchlist_event,
            )

        if isinstance(c, RouteNode):
            return self._run_route_step(
                svc=svc,
                workflow_id=workflow_id,
                entry_cfg=entry_cfg,
                all_steps=all_steps,
                step=step,
                state=state,
                rows=rows,
                cache=cache,
                evidence=evidence,
                input_total=input_total,
                virtual_now=virtual_now,
                snapshots=snapshots,
                rank_backed=rank_backed,
                check_deadline=check_deadline,
            )

        if isinstance(c, ComputeNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            comp = calculate_compute_detailed(
                svc,
                step.node.node_id,
                step.node.name,
                c,
                members,
                snapshots,
                cache,
                evidence,
                entry_cfg.result_seconds,
                check_deadline,
                rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            skipped = tuple(m for m in comp.members if m.problem is not None)
            result = tuple(m for m in comp.members if m.problem is None)
            status: ResultStatus = (
                "not_computable" if (skipped and not result) else ("partial" if skipped else "succeeded")
            )
            prob = skipped[0].problem if status == "not_computable" else None
            port_id = step.output_ports[0].port.port_id if step.output_ports else ""
            deliveries = (PortDelivery(port_id, result, skipped),)
            return (
                self._build_node_result(
                    state, status, deliveries, evidence, input_total, problem=prob, set_stats=comp.set_stats
                ),
                deliveries if status in ("succeeded", "partial") else None,
            )

        if isinstance(c, SortNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            sorted_res = calculate_sort(
                svc,
                step.node.node_id,
                c,
                members,
                snapshots,
                cache,
                evidence,
                entry_cfg.result_seconds,
                check_deadline,
                rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            skipped = tuple(m for m in sorted_res.members if m.problem is not None)
            result = tuple(m for m in sorted_res.members if m.problem is None)
            if sorted_res.all_incomputable:
                status = "not_computable"
                prob = (
                    skipped[0].problem
                    if skipped
                    else Problem("missing_input", "排序全员不可计算", node_id=step.node.node_id)
                )
            else:
                status = "partial" if skipped else "succeeded"
                prob = None
            port_id = step.output_ports[0].port.port_id if step.output_ports else ""
            deliveries = (PortDelivery(port_id, result, skipped),)
            return (
                self._build_node_result(
                    state, status, deliveries, evidence, input_total, problem=prob, set_stats=sorted_res.set_stats
                ),
                deliveries if status in ("succeeded", "partial") else None,
            )

        if isinstance(c, WatchlistWriteNode):
            return self._run_watchlist_write_step(
                workflow_id=workflow_id,
                entry_id=entry_id,
                run_id=run_id,
                chain_id=chain_id,
                chain_path=chain_path,
                step=step,
                state=state,
                rows=rows,
                evidence=evidence,
                input_total=input_total,
                virtual_now=virtual_now,
                trading_date=trading_date,
                round_watchlist_diffs=round_watchlist_diffs,
                derived_watchlist_diffs=derived_watchlist_diffs,
            )

        if isinstance(c, CancelNode):
            return self._run_cancel_step(
                workflow_id=workflow_id,
                run_id=run_id,
                chain_path=chain_path,
                step=step,
                state=state,
                rows=rows,
                evidence=evidence,
                input_total=input_total,
                virtual_now=virtual_now,
                trading_date=trading_date,
                round_cancels=round_cancels,
            )

        fetched = self._run_basic_step(
            svc=svc,
            workflow_id=workflow_id,
            entry_cfg=entry_cfg,
            step=step,
            rows=rows,
            cache=cache,
            evidence=evidence,
            virtual_now=virtual_now,
            trading_date=trading_date,
            snapshots=snapshots,
            rank_backed=rank_backed,
            source_snapshots=source_snapshots,
            trade_sizing=trade_sizing,
            check_deadline=check_deadline,
        )
        if isinstance(fetched, SourceResult):
            prob = fetched.problem or Problem(
                "timeout",
                f"来源 {fetched.plugin_id}/{fetched.strategy_id} 在当前虚拟时刻尚未发布就绪",
                node_id=step.node.node_id,
            )
            ports = tuple(
                replace(p, status="waiting", total=0, skipped_total=0, input_total=input_total, hit_ratio=None)
                for p in state.ports
            )
            return (
                replace(
                    state,
                    status="waiting",
                    total=0,
                    skipped_total=0,
                    input_total=input_total,
                    deadline=evidence.deadline,
                    deadline_reason=evidence.deadline_reason,
                    inputs=tuple(evidence.stamps.values()),
                    problem=prob,
                    ports=ports,
                ),
                None,
            )

        if isinstance(c, TradeNode):
            inherit_units = c.unit_scope == "inherit"
            missing_units = (
                tuple(
                    replace(
                        m,
                        problem=Problem(
                            "missing_input",
                            "该证券无交易单元归属，无法沿用输入归属生成交易意图",
                            node_id=step.node.node_id,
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
                        node_id=step.node.node_id,
                        subject=m.subject,
                    ),
                )
                for m in fetched
                if m.problem is None and m.trade_restricted
            )
            skipped = tuple(m for m in fetched if m.problem is not None) + restricted + missing_units
            if result and c.rule.pricing.mode in ("field", "formula"):
                evaluated = calculate_trade_pricing(
                    svc,
                    step.node.node_id,
                    c,
                    result,
                    snapshots,
                    cache,
                    evidence,
                    entry_cfg.result_seconds,
                    check_deadline,
                    rank_data_backed=(
                        rank_backed.get((step.inputs[0].source_node_id, step.inputs[0].source_port_id), False)
                        if step.inputs
                        else False
                    ),
                )
                for pos, ev in evaluated.items():
                    trade_pricing[step.node.node_id, pos] = ev
        else:
            skipped = tuple(m for m in fetched if m.problem is not None)
            result = tuple(m for m in fetched if m.problem is None)

        if skipped and not result and not isinstance(c, (SetNode, TakeNode)):
            status = "not_computable"
            prob = skipped[0].problem
        else:
            status = "partial" if skipped else "succeeded"
            prob = None
        port_id = step.output_ports[0].port.port_id if step.output_ports else ""
        deliveries = (PortDelivery(port_id, result, skipped),)
        return (
            self._build_node_result(state, status, deliveries, evidence, input_total, problem=prob),
            deliveries if status in ("succeeded", "partial") else None,
        )

    def _run_event_trigger_step(
        self: BacktestSandbox,
        *,
        step: Step,
        state: NodeResult,
        evidence: Evidence,
        virtual_now: datetime,
        trading_date: date,
        result_seconds: int,
        order_event: OrderEventFacts | None,
        watchlist_event: WatchlistEventFacts | None,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        members: list[Member] = []
        if watchlist_event is not None:
            evidence.add(
                Stamp(
                    identity(),
                    watchlist_event.event_time,
                    None,
                    trading_date,
                    f"watchlist_event:{watchlist_event.watchlist_id}",
                )
            )
            for wm in watchlist_event.members:
                computed = tuple(
                    ComputedValue(
                        source_node_id=sf.source_node_id or "",
                        source_node_name=sf.source_node_name or watchlist_event.watchlist_name,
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
                    ).with_name(wm.security.name or self.pit_market.cached_name(wm.security))
                )
        elif order_event is not None:
            evidence.add(
                Stamp(identity(), order_event.event_time, None, trading_date, f"order_event:{order_event.order_id}")
            )
            with self._uow.read() as tx:
                positions = self._ledger.positions(tx, (order_event.unit_id,), as_of=trading_date)
            evidence.add(Stamp(identity(), virtual_now, None, trading_date, "ledger.positions"), result_seconds)
            held = next(
                (
                    p
                    for p in positions
                    if p.position.security.market == order_event.security.market
                    and p.position.security.code == order_event.security.code
                ),
                None,
            )
            holdings: tuple[MemberHolding, ...] = ()
            shares = 0
            if held is not None and held.shares > 0:
                holdings = (MemberHolding(order_event.unit_id, held.shares, held.sellable_shares, held.cost_price),)
                shares = held.shares
            members.append(
                Member(
                    order_event.security,
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    shares,
                    holdings=holdings,
                    unit_ids=(order_event.unit_id,),
                    order_event=order_event,
                ).with_name(order_event.security.name or self.pit_market.cached_name(order_event.security))
            )
        else:
            raise Rejected(Problem("invalid", "事件入口缺少事件载荷", node_id=step.node.node_id))

        ordered = tuple(members)
        deliveries = (PortDelivery("out", ordered), PortDelivery("start", ()))
        return (
            self._build_node_result(state, "succeeded", deliveries, evidence, 0, total_override=len(ordered)),
            deliveries,
        )

    def _run_route_step(
        self: BacktestSandbox,
        *,
        svc: WorkflowCommands,
        workflow_id: str,
        entry_cfg: TriggerNode,
        all_steps: tuple[Step, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        snapshots: dict[str, FormulaSnapshot],
        rank_backed: Mapping[tuple[str, str], bool],
        check_deadline: Callable[[], None],
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        cfg = step.node.config
        assert isinstance(cfg, RouteNode)
        inp = step.inputs[0]
        members = rows[inp.source_node_id, inp.source_port_id]
        routed = calculate_route(
            svc,
            step.node.node_id,
            cfg,
            members,
            snapshots,
            cache,
            evidence,
            entry_cfg.result_seconds,
            check_deadline,
            rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
        )
        if routed.gating is not None and has_stateful_rules(cfg):
            trading_day = virtual_now.astimezone(BEIJING).date()
            fingerprints = {
                rule.port_id: condition_fingerprint(cfg, rule, snapshots, steps=all_steps, node_id=step.node.node_id)
                for rule in cfg.rules
                if rule_is_stateful(rule)
            }
            existing_by_port = {
                port_id: self._get_route_history(workflow_id, step.node.node_id, port_id, fp, trading_day)
                for port_id, fp in fingerprints.items()
            }
            gated = apply_route_gating(
                workflow_id=workflow_id,
                node_id=step.node.node_id,
                config=cfg,
                gating=routed.gating,
                fingerprints=fingerprints,
                existing_by_port=existing_by_port,
                observed_at=virtual_now,
                trading_date=trading_day,
                collapse=_collapse_by_security,
            )
            for h in gated.history_updates:
                hist_map = self._get_route_history(workflow_id, h.node_id, h.port_id, h.fingerprint, h.trading_date)
                hist_map[(h.unit_id, h.security)] = h
            incomputable_delivered = tuple(replace(m, trade_restricted=True) for m in gated.incomputable)
            deliveries = tuple(
                PortDelivery(
                    ROUTE_INCOMPUTABLE_PORT_ID,
                    delivered=incomputable_delivered,
                    skipped=gated.upstream_skipped,
                )
                if ps.port.port_id == ROUTE_INCOMPUTABLE_PORT_ID
                else PortDelivery(
                    ps.port.port_id,
                    delivered=gated.by_port.get(ps.port.port_id, ()),
                    skipped=gated.skipped_by_port.get(ps.port.port_id, ()),
                )
                for ps in step.output_ports
            )
            routed_total = len({member.subject for items in gated.by_port.values() for member in items})
            status: ResultStatus = "partial" if gated.skipped else "succeeded"
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    evidence,
                    input_total,
                    total_override=routed_total,
                    skipped_override=len(gated.skipped),
                    set_stats=routed.set_stats,
                ),
                deliveries,
            )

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
        status = "partial" if routed.skipped else "succeeded"
        routed_total = len({member.subject for items in routed.by_port.values() for member in items})
        return (
            self._build_node_result(
                state,
                status,
                deliveries,
                evidence,
                input_total,
                total_override=routed_total,
                skipped_override=len(routed.skipped),
                set_stats=routed.set_stats,
            ),
            deliveries,
        )

    def _run_watchlist_write_step(
        self: BacktestSandbox,
        *,
        workflow_id: str,
        entry_id: str,
        run_id: str,
        chain_id: str,
        chain_path: tuple[str, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        trading_date: date,
        round_watchlist_diffs: list[WatchlistDiff],
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
    ) -> tuple[NodeResult, tuple[PortDelivery, ...] | None]:
        cfg = step.node.config
        assert isinstance(cfg, WatchlistWriteNode)
        inp = step.inputs[0]
        upstream = rows[inp.source_node_id, inp.source_port_id]
        definite = tuple(m for m in upstream if m.problem is None)
        unknown = tuple(m for m in upstream if m.problem is not None)

        if cfg.operation == "replace" and unknown:
            prob = Problem(
                "insufficient_evidence",
                f"存在 {len(unknown)} 只归属未知股票，本次覆盖失败并保留原股票池",
                node_id=step.node.node_id,
            )
            deliveries = (PortDelivery("", (), unknown),)
            return (
                self._build_node_result(
                    state, "failed", deliveries, evidence, input_total, problem=prob, skipped_override=len(unknown)
                ),
                None,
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
            snap_fields = (
                tuple(by_name[name] for name in cfg.capture_fields if name in by_name)
                if capture_set
                else tuple(by_name.values())
            )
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
                problem=m.problem or Problem("missing_input", "归属未知", node_id=step.node.node_id, subject=m.subject),
            )
            for m in unknown
        )

        diff = self._watchlists.write(
            cfg.watchlist_id,
            cfg.operation,
            entries,
            update_existing=cfg.update_existing,
            skipped=skipped_members,
            at=virtual_now,
            deadline=evidence.deadline,
        )
        round_watchlist_diffs.append(diff)
        if diff.joined or diff.removed:
            derived_watchlist_diffs.append(
                (
                    diff,
                    WatchlistWriteOrigin(
                        workflow_id=workflow_id,
                        entry_id=entry_id,
                        node_id=step.node.node_id,
                        run_id=run_id,
                        chain_id=chain_id,
                        chain_path=chain_path,
                    ),
                )
            )

        evidence.add(Stamp(identity(), virtual_now, None, trading_date, f"bt_watchlist_write:{cfg.watchlist_id}"))
        status: ResultStatus = "partial" if unknown else "succeeded"
        deliveries = (PortDelivery("", definite, unknown),)
        built = self._build_node_result(
            state,
            status,
            deliveries,
            evidence,
            input_total,
            total_override=len(definite),
            skipped_override=len(unknown),
        )
        return replace(built, watchlist_diff=diff), deliveries

    def _run_cancel_step(
        self: BacktestSandbox,
        *,
        workflow_id: str,
        run_id: str,
        chain_path: tuple[str, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        trading_date: date,
        round_cancels: list[ReplayCancelRecord],
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        cfg = step.node.config
        assert isinstance(cfg, CancelNode)
        inp = step.inputs[0]
        incoming = rows[inp.source_node_id, inp.source_port_id]
        inherit_units = cfg.unit_scope == "inherit"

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
                            node_id=step.node.node_id,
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
                            node_id=step.node.node_id,
                            subject=m.subject,
                        ),
                    )
                )
            else:
                valid_members.append(m)

        if not valid_members:
            status: ResultStatus = "not_computable" if skipped else "succeeded"
            deliveries = (PortDelivery("", (), tuple(skipped)),)
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    evidence,
                    input_total,
                    problem=skipped[0].problem if skipped else None,
                    skipped_override=len(skipped),
                ),
                deliveries,
            )

        member_target_units: dict[tuple[str, str], tuple[str, ...]] = {}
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
            member_target_units[(m.security.market, m.security.code)] = uids
            for uid in uids:
                if uid not in all_unit_ids:
                    all_unit_ids.append(uid)

        open_orders = self.list_open_order_snapshots(
            unit_ids=tuple(all_unit_ids),
            workflow_id=workflow_id if cfg.scope == "current_workflow" else None,
            side=cfg.side,
        )
        actions_by_sec: dict[tuple[str, str], list[MemberCancelAction]] = defaultdict(list)
        for snap in open_orders:
            sec_key = (snap.security.market, snap.security.code)
            target_uids = member_target_units.get(sec_key)
            if not target_uids or snap.unit_id not in target_uids:
                continue
            rem_before = snap.remaining_shares
            wait_s = max(0.0, (virtual_now - snap.submitted_at).total_seconds())
            _, outcome, reason = self.request_order_cancel(
                snap.order_id,
                incoming_path=chain_path,
                defer_in_no_cancel_window=True,
            )
            actions_by_sec[sec_key].append(
                MemberCancelAction(
                    order_id=snap.order_id,
                    plan_id=snap.plan_id,
                    workflow_id=snap.workflow_id,
                    source_node_id=snap.source_node_id,
                    unit_id=snap.unit_id,
                    environment="simulated",
                    side=snap.side,
                    order_price=snap.order_price,
                    order_shares=snap.order_shares,
                    filled_shares=snap.filled_shares,
                    remaining_shares=rem_before,
                    wait_seconds=wait_s,
                    outcome=outcome,
                    reason=reason,
                )
            )
            replay_outcome = (
                "deferred_after_auction"
                if outcome == "requested"
                else (
                    "confirmed"
                    if outcome == "confirmed"
                    else ("already_requested" if outcome == "already_requested" else "rejected")
                )
            )
            cancel_rec = ReplayCancelRecord(
                cancel_id=f"btcancel-{identity()}",
                run_id=run_id,
                workflow_id=workflow_id,
                node_id=step.node.node_id,
                order_id=snap.order_id,
                unit_id=snap.unit_id,
                security=snap.security,
                side=snap.side,
                requested_at=virtual_now,
                outcome=replay_outcome,
                cancelled_shares=rem_before if outcome == "confirmed" else 0,
                reason=reason,
            )
            round_cancels.append(cancel_rec)
            self._cancels.append(cancel_rec)

        delivered = tuple(
            replace(m, cancel_actions=tuple(actions_by_sec.get((m.security.market, m.security.code), ())))
            for m in valid_members
        )
        evidence.add(Stamp(identity(), virtual_now, None, trading_date, f"bt_cancel:{cfg.scope}"))
        status = "partial" if skipped else "succeeded"
        deliveries = (PortDelivery("", delivered, tuple(skipped)),)
        return (
            self._build_node_result(
                state,
                status,
                deliveries,
                evidence,
                input_total,
                total_override=len(delivered),
                skipped_override=len(skipped),
            ),
            deliveries,
        )

    def _run_basic_step(
        self: BacktestSandbox,
        *,
        svc: WorkflowCommands,
        workflow_id: str,
        entry_cfg: TriggerNode,
        step: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        evidence: Evidence,
        virtual_now: datetime,
        trading_date: date,
        snapshots: dict[str, FormulaSnapshot],
        rank_backed: Mapping[tuple[str, str], bool],
        source_snapshots: dict[str, frozenset[Security]],
        trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]],
        check_deadline: Callable[[], None],
    ) -> tuple[Member, ...] | SourceResult:
        c = step.node.config
        if isinstance(c, SecuritiesNode):
            evidence.add(Stamp(identity(), virtual_now, None, trading_date, "workflow.securities"))
            return tuple(
                Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or self.pit_market.cached_name(sec))
                for sec in sorted(c.securities, key=order_key)
            )
        if isinstance(c, WatchlistNode):
            _, members = self._watchlists.read_members(c.watchlist_id)
            evidence.add(Stamp(identity(), virtual_now, None, trading_date, f"watchlist:{c.watchlist_id}"))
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
                ).with_name(wm.security.name or self.pit_market.cached_name(wm.security))
                for wm in members
            )
        if isinstance(c, SourceNode):
            data = self.pit_sources.candidates(c.plugin_id, c.strategy_id, trading_date, evidence.deadline)
            if data.status == "pending":
                return data
            assert data.snapshot_id is not None
            evidence.add(Stamp(data.snapshot_id, data.received_at, None, trading_date, data.plugin_id))
            source_ref = f"{data.plugin_id}/{c.strategy_id}"
            unique_members = tuple(sorted(set(data.members), key=order_key))
            source_snapshots[source_ref] = frozenset(unique_members)
            return tuple(
                Member(sec, (source_ref,), {}, (), None, None, None, None, strategy_hit_count=1).with_name(
                    sec.name or self.pit_market.cached_name(sec)
                )
                for sec in unique_members
            )
        if isinstance(c, OpenOrdersNode):
            orders = self.list_open_order_snapshots(
                unit_ids=c.unit_ids,
                workflow_id=workflow_id if c.scope == "current_workflow" else None,
                side=c.side,
            )
            evidence.add(
                Stamp(identity(), virtual_now, None, trading_date, "execution.open_orders"), entry_cfg.result_seconds
            )
            by_sec_orders: dict[Security, list[MemberOpenOrder]] = {}
            order_names: dict[Security, str | None] = {}
            for o in orders:
                sec = Security(o.security.market, o.security.code)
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
                        wait_seconds=max(0.0, (virtual_now - o.submitted_at).total_seconds()),
                    )
                )
                if sec not in order_names or (not order_names[sec] and o.security.name):
                    order_names[sec] = o.security.name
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
                ).with_name(order_names.get(sec) or self.pit_market.cached_name(sec))
                for sec, sec_orders in sorted(by_sec_orders.items(), key=lambda pair: order_key(pair[0]))
            )
        if isinstance(c, PositionsNode):
            with self._uow.read() as tx:
                positions = self._ledger.positions(tx, c.unit_ids, as_of=trading_date)
            evidence.add(
                Stamp(identity(), virtual_now, None, trading_date, "ledger.positions"), entry_cfg.result_seconds
            )
            by_sec: dict[Security, list[MemberHolding]] = {}
            names: dict[Security, str | None] = {}
            for p in sorted(positions, key=lambda item: order_key(item.position)):
                sec = Security(p.position.security.market, p.position.security.code)
                by_sec.setdefault(sec, []).append(
                    MemberHolding(p.position.unit_id, p.shares, p.sellable_shares, p.cost_price)
                )
                if sec not in names or (not names[sec] and p.position.security.name):
                    names[sec] = p.position.security.name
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
                ).with_name(names.get(sec) or self.pit_market.cached_name(sec))
                for sec, holdings in sorted(by_sec.items(), key=lambda pair: order_key(pair[0]))
            )
        if isinstance(c, SetNode):
            return combine(
                c,
                tuple((inp.target_port_id, rows[inp.source_node_id, inp.source_port_id]) for inp in step.inputs),
                source_snapshots=source_snapshots,
                required_sources=step.source_strategies,
            )
        inp = step.inputs[0]
        members = rows[inp.source_node_id, inp.source_port_id]
        if isinstance(c, TakeNode):
            valid = tuple(m for m in members if m.problem is None)
            return valid[: c.count] + tuple(m for m in members if m.problem is not None)
        if isinstance(c, TradeNode):
            trade_sizing[step.node.node_id] = evaluate_trade_sizing(
                svc,
                step.node.node_id,
                c,
                members,
                snapshots,
                cache,
                evidence,
                entry_cfg.result_seconds,
                check_deadline,
                rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            return members
        return members

    @staticmethod
    def _build_node_result(
        state: NodeResult,
        status: ResultStatus,
        deliveries: tuple[PortDelivery, ...],
        evidence: Evidence,
        input_total: int,
        *,
        problem: Problem | None = None,
        total_override: int | None = None,
        skipped_override: int | None = None,
        set_stats: tuple[SetStatSummary, ...] = (),
    ) -> NodeResult:
        by_port = {d.port_id: d for d in deliveries}
        ports = tuple(
            PortResult(
                result_id=p.result_id,
                run_id=p.run_id,
                node_id=p.node_id,
                port_id=p.port_id,
                status=status,
                total=len(by_port[p.port_id].delivered) if p.port_id in by_port else 0,
                skipped_total=len(by_port[p.port_id].skipped) if p.port_id in by_port else 0,
                input_total=input_total,
                hit_ratio=(
                    len(by_port[p.port_id].delivered) / input_total
                    if input_total > 0 and p.port_id in by_port and status in ("succeeded", "partial")
                    else None
                ),
            )
            for p in state.ports
        )
        total = total_override if total_override is not None else sum(len(d.delivered) for d in deliveries)
        skipped_total = skipped_override if skipped_override is not None else sum(len(d.skipped) for d in deliveries)
        return replace(
            state,
            status=status,
            total=total,
            skipped_total=skipped_total,
            input_total=input_total,
            deadline=evidence.deadline,
            deadline_reason=evidence.deadline_reason,
            inputs=tuple(evidence.stamps.values()),
            problem=problem,
            ports=ports,
            set_stats=set_stats,
        )

    def _handoff_round_trades(
        self: BacktestSandbox,
        *,
        workflow_id: str,
        run_id: str,
        graph: Graph,
        entry_cfg: TriggerNode,
        steps: tuple[Step, ...],
        states: dict[str, NodeResult],
        rows: Mapping[tuple[str, str], tuple[Member, ...]],
        trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation],
        trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]],
        virtual_now: datetime,
    ) -> tuple[
        tuple[Plan, ...],
        tuple[tuple[Intent, PlanningSkip], ...],
        tuple[TracePlanningSkip, ...],
        tuple[Order, ...],
    ]:
        intents: list[Intent] = []
        for step in steps:
            n = step.node
            cfg = n.config
            st = states[n.node_id]
            if not isinstance(cfg, TradeNode) or st.status not in ("succeeded", "partial"):
                continue
            valid_members = tuple(
                m for m in rows.get((n.node_id, ""), ()) if m.problem is None and not m.trade_restricted
            )
            unit_secs: dict[str, set[Security]] = {}
            for m in valid_members:
                for uid in trade_member_units(cfg, m):
                    unit_secs.setdefault(uid, set()).add(m.security)
            batch_sizes = Counter({uid: len(secs) for uid, secs in unit_secs.items()})
            evaluated = trade_sizing.get(n.node_id, {})
            for seq, m in enumerate(valid_members, 1):
                intents.extend(
                    replace(intent, environment="simulated")
                    for intent in _trade_intents(
                        n,
                        st,
                        seq,
                        m,
                        pricing_by_pos=trade_pricing,
                        evaluated=evaluated,
                        batch_sizes=batch_sizes,
                    )
                )

        if not intents:
            return (), (), (), ()

        batch_id = f"btbatch-{identity()}"
        batch = Batch(
            batch_id=batch_id,
            workflow_id=workflow_id,
            run_id=run_id,
            intents=tuple(intents),
            plan_seconds=entry_cfg.plan_seconds,
        )
        raw_plans = self._plan_and_submit_batch(batch)
        saved_batch = self._planning_store.batches.get(batch_id, batch)
        intents_by_id = {i.intent_id: i for i in saved_batch.intents}
        nodes_by_id = {n.node_id: n for n in graph.nodes}

        skips: list[tuple[Intent, PlanningSkip]] = []
        trace_skips: list[TracePlanningSkip] = []
        for dec in self._planning_store.decisions_by_batch.get(batch_id, ()):
            if dec.reason == PLANNED_REASON:
                continue
            intent = intents_by_id.get(dec.intent_id)
            if intent is None:
                continue
            pskip = PlanningSkip(
                intent_id=dec.intent_id,
                reason=dec.reason,
                blocking_plan_id=dec.blocking_plan_id,
                blocking_order_id=dec.blocking_order_id,
                conflicting_intent_ids=dec.conflicting_intent_ids,
                conflicting_node_ids=dec.conflicting_node_ids,
            )
            skips.append((intent, pskip))
            node_obj = nodes_by_id.get(intent.node_id)
            trace_skips.append(
                TracePlanningSkip(
                    intent_id=dec.intent_id,
                    node_id=intent.node_id,
                    node_name=_node_display_name(node_obj) if node_obj is not None else intent.node_id,
                    action=intent.action,
                    reason=dec.reason,
                    blocking_plan_id=dec.blocking_plan_id,
                    blocking_order_id=dec.blocking_order_id,
                    conflicting_intent_ids=dec.conflicting_intent_ids,
                    conflicting_node_ids=dec.conflicting_node_ids,
                )
            )

        submitted_plans: list[Plan] = []
        submitted_orders: list[Order] = []
        trading_date = virtual_now.astimezone(BEIJING).date()

        for plan in raw_plans:
            if plan.status not in ("pending", "authorized"):
                submitted_plans.append(plan)
                continue
            order_id = f"btord-{identity()}"
            try:
                with self._uow.write() as tx:
                    self._ledger.reserve(tx, order_id, plan, account=None)
                    sub_plan = replace(plan, status="submitted", reason=None)
                    self._planning_store.save_plan(tx, sub_plan)
                    order = Order(
                        order_id=order_id,
                        plan_id=sub_plan.plan_id,
                        external_order_id=order_id,
                        send_state="terminal_received",
                        acceptance="accepted",
                        termination="open",
                        cancel_state="none",
                        filled_shares=0,
                        filled_amount=Decimal(0),
                        calculated_fee=Decimal(0),
                        reconciliation="tracking",
                        environment="simulated",
                        effective_at=virtual_now,
                        remaining_shares=sub_plan.shares,
                        waiting_reason=initial_waiting_reason(virtual_now),
                        actions=OrderActions(can_cancel=True),
                    )
                    self._planning_store.save_order(tx, order)
            except Rejected as exc:
                invalid_plan = replace(plan, status="invalid", reason=exc.problem.message)
                with self._uow.write() as tx:
                    self._planning_store.save_plan(tx, invalid_plan)
                submitted_plans.append(invalid_plan)
                continue

            submitted_plans.append(sub_plan)
            submitted_orders.append(order)
            self._day_orders_submitted[(trading_date, sub_plan.position.unit_id)] += 1

        return tuple(submitted_plans), tuple(skips), tuple(trace_skips), tuple(submitted_orders)
