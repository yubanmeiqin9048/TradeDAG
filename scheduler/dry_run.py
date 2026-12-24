from __future__ import annotations

from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from threading import Lock
from typing import TYPE_CHECKING, Literal, cast

from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security, Side, deadline_after
from contracts.data import Stamp
from contracts.dry_run import (
    DryRunEntryReport,
    DryRunEventSample,
    DryRunPortMembers,
    DryRunPreviewCancel,
    DryRunPreviewSkip,
    DryRunResetResult,
    DryRunResponse,
    DryRunSourceKind,
    DryRunStatus,
    EventSamplesResponse,
)
from contracts.execution import Batch, Plan
from contracts.formulas import FormulaSnapshot
from contracts.ledger import (
    TradingMode,
    UnitRiskConstraint,
    merge_unit_risk_constraints,
    synthesize_unit_risk,
)
from contracts.sources import EphemeralPublications, SourceResult
from contracts.watchlists import WatchlistDiff, WatchlistMember, WatchlistSkippedMember, WatchlistSnapshotField
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelNode,
    ComputedValue,
    ComputeNode,
    ConditionHistoryRecord,
    EntryEventKind,
    Graph,
    Member,
    MemberCancelAction,
    MemberHolding,
    MemberOpenOrder,
    Node,
    NodeResult,
    OpenOrdersNode,
    OrderEventFacts,
    OrderEventKind,
    OrderEventSchedule,
    OrderEventScope,
    PortResult,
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
    UnitRiskAction,
    UnitRiskEventChangeKind,
    UnitRiskEventFacts,
    UnitRiskEventSchedule,
    UnitRiskNode,
    WatchlistEventChange,
    WatchlistEventFacts,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
    is_event_schedule,
)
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
from scheduler.condition_history import (
    apply_route_gating,
    condition_fingerprint,
    has_stateful_rules,
    rule_is_stateful,
)
from scheduler.graph import Step, entry_scopes, uses
from scheduler.runner import (
    PinnedServiceView,
    PortDelivery,
    _input_total,
    _merge_computed_values,
    _trade_intents,
    _upstream_control_action,
    pin_providers,
)
from scheduler.store import dump, identity
from scheduler.watchlists import WatchlistWriteEntry

if TYPE_CHECKING:
    from scheduler.commands import WorkflowCommands


_ORDER_EVENT_LABELS: dict[OrderEventKind, str] = {
    "each_fill": "每笔成交",
    "first_fill": "首次成交",
    "all_filled": "全部成交",
    "cancelled_remainder": "已撤余量",
    "rejected_or_unsent": "拒单或未发",
    "any_terminal": "任意终结",
}

_SIDE_LABELS: dict[Side, str] = {"buy": "买入", "sell": "卖出"}
_TRADING_MODE_LABELS: dict[TradingMode, str] = {
    "allow_all": "允许买卖",
    "reduce_only": "只减不增",
    "paused": "暂停委托",
}


@dataclass(frozen=True)
class DryRunEventInput:
    """
    试运行事件触发入口的事件样本输入；支持选用已有真实事件样本或提供手动构造的事件载荷。
    """

    manual: bool = False
    sample_id: str | None = None
    event_time: datetime | None = None
    watchlist_event: WatchlistEventFacts | None = None
    order_event: OrderEventFacts | None = None
    unit_risk_event: UnitRiskEventFacts | None = None


@dataclass
class DryRunSession:
    """
    单个试运行会话的内存隔离态；保存临时股票池、来源快照与条件历史，不写入正式存储。
    """

    watchlists: dict[tuple[str, str], tuple[WatchlistMember, ...]] = field(default_factory=dict)
    source_publications: EphemeralPublications = field(default_factory=EphemeralPublications)
    condition_history: dict[tuple[str, str, str, date], dict[tuple[str, Security], ConditionHistoryRecord]] = field(
        default_factory=dict
    )

    def clone(self) -> DryRunSession:
        return DryRunSession(
            watchlists=dict(self.watchlists),
            source_publications=self.source_publications.clone(),
            condition_history={k: dict(v) for k, v in self.condition_history.items()},
        )


class DryRunManager:
    """
    管理按 `(workflow_id, session_id)` 隔离的内存试运行会话，不落盘，支持随时重置。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._sessions: dict[tuple[str, str], DryRunSession] = {}

    def get_or_create(self, workflow_id: str, session_id: str) -> DryRunSession:
        key = (workflow_id, session_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = DryRunSession()
                self._sessions[key] = session
            return session

    def reset(self, workflow_id: str, session_id: str) -> DryRunResetResult:
        key = (workflow_id, session_id)
        with self._lock:
            existed = self._sessions.pop(key, None) is not None
        return DryRunResetResult(workflow_id=workflow_id, session_id=session_id, cleared=existed)


def _node_display_name(node: Node) -> str:
    if node.name.strip():
        return node.name.strip()
    return node.node_id


def _reachable_from_trigger(graph: Graph, trigger_id: str) -> set[str]:
    nodes = {n.node_id: n for n in graph.nodes}
    trigger = nodes.get(trigger_id)
    if trigger is None or not isinstance(trigger.config, TriggerNode):
        return set()
    outgoing_start: dict[str, list[str]] = {}
    outgoing_data: dict[str, list[str]] = {}
    for e in graph.edges:
        if e.source_node_id in nodes and e.target_node_id in nodes:
            if e.kind == "start":
                outgoing_start.setdefault(e.source_node_id, []).append(e.target_node_id)
            else:
                outgoing_data.setdefault(e.source_node_id, []).append(e.target_node_id)

    reached: set[str] = set()
    queue: deque[str] = deque()
    if is_event_schedule(trigger.config.schedule):
        reached.add(trigger_id)
        queue.append(trigger_id)
    for dst in outgoing_start.get(trigger_id, ()):
        if dst not in reached:
            reached.add(dst)
            queue.append(dst)
    while queue:
        cur = queue.popleft()
        for dst in outgoing_data.get(cur, ()):
            if dst not in reached:
                reached.add(dst)
                queue.append(dst)
        for dst in outgoing_start.get(cur, ()):
            if dst not in reached:
                reached.add(dst)
                queue.append(dst)
    return reached


def _upstream_data_dependencies(graph: Graph, target_node_id: str) -> set[str]:
    nodes = {n.node_id: n for n in graph.nodes}
    incoming_deps: dict[str, list[str]] = {}
    for e in graph.edges:
        if (
            e.source_node_id in nodes
            and e.target_node_id in nodes
            and (e.kind == "data" or not isinstance(nodes[e.source_node_id].config, TriggerNode))
        ):
            incoming_deps.setdefault(e.target_node_id, []).append(e.source_node_id)
    needed: set[str] = {target_node_id}
    queue: deque[str] = deque([target_node_id])
    while queue:
        cur = queue.popleft()
        for src in incoming_deps.get(cur, ()):
            if src not in needed:
                needed.add(src)
                queue.append(src)
    return needed


def _covering_entries_for_target(graph: Graph, target_node_id: str) -> list[Node]:
    triggers = [n for n in graph.nodes if isinstance(n.config, TriggerNode)]
    nodes = {n.node_id: n for n in graph.nodes}
    target = nodes.get(target_node_id)
    if target is None:
        return []
    if isinstance(target.config, TriggerNode):
        return [target]
    return [t for t in triggers if target_node_id in _reachable_from_trigger(graph, t.node_id)]


def _extract_partial_graph(graph: Graph, entry_id: str, target_node_id: str | None) -> Graph:
    if target_node_id is not None:
        keep_ids = {entry_id} | _upstream_data_dependencies(graph, target_node_id)
    else:
        reached = _reachable_from_trigger(graph, entry_id)
        keep_ids = {entry_id} | reached
        for nid in tuple(reached):
            keep_ids |= _upstream_data_dependencies(graph, nid)

    nodes = {n.node_id: n for n in graph.nodes}
    keep_nodes = tuple(n for n in graph.nodes if n.node_id in keep_ids)
    keep_edges = tuple(
        e
        for e in graph.edges
        if e.source_node_id in keep_ids
        and e.target_node_id in keep_ids
        and (
            e.kind == "data"
            or e.source_node_id == entry_id
            or not isinstance(nodes[e.source_node_id].config, TriggerNode)
        )
    )
    return Graph(nodes=keep_nodes, edges=keep_edges)


def _format_watchlist_sample_label(facts: WatchlistEventFacts, *, manual: bool = False) -> str:
    verb = "加入" if facts.change == "joined" else "移出"
    codes = [f"{m.security.market}.{m.security.code}" for m in facts.members[:2]]
    suffix = " 等" if len(facts.members) > 2 else ""
    base = (
        f"{facts.watchlist_name or facts.watchlist_id} · {verb} {len(facts.members)} 只（{'、'.join(codes)}{suffix}）"
    )
    return f"[手动样本] {base}" if manual else base


def _format_order_sample_label(facts: OrderEventFacts, *, manual: bool = False) -> str:
    kind_label = _ORDER_EVENT_LABELS.get(facts.event_kind, facts.event_kind)
    side_label = _SIDE_LABELS.get(facts.side, facts.side)
    sec_label = f"{facts.security.market}.{facts.security.code}"
    if facts.security.name:
        sec_label = f"{facts.security.name}({sec_label})"
    qty = facts.fill_shares if facts.fill_shares is not None else (facts.cumulative_filled_shares or 0)
    price = facts.fill_price if facts.fill_price is not None else facts.average_fill_price
    price_text = f" @ {price}" if price is not None else ""
    base = f"{kind_label} · {sec_label} {side_label} {qty} 股{price_text}"
    return f"[手动样本] {base}" if manual else base


def _format_unit_risk_sample_label(facts: UnitRiskEventFacts, *, manual: bool = False) -> str:
    prev_mode = _TRADING_MODE_LABELS.get(facts.previous_trading_mode, facts.previous_trading_mode)
    new_mode = _TRADING_MODE_LABELS.get(facts.new_trading_mode, facts.new_trading_mode)
    prev_cap = f"{(facts.previous_total_position_pct * 100).normalize():f}%"
    new_cap = f"{(facts.new_total_position_pct * 100).normalize():f}%"
    base = f"{facts.unit_id} · {prev_mode}→{new_mode} · 上限 {prev_cap}→{new_cap}"
    if facts.overweight_pct is not None and facts.overweight_pct > 0:
        ow = f"{(facts.overweight_pct * 100).normalize():f}%"
        base += f"（超仓 {ow}）"
    return f"[手动样本] {base}" if manual else base


def _resolve_trigger_schedule(
    service: WorkflowCommands,
    workflow_id: str,
    entry_id: str,
    *,
    event_type: EntryEventKind | None = None,
    watchlist_id: str | None = None,
    change: WatchlistEventChange | None = None,
    event_kind: OrderEventKind | None = None,
    scope: OrderEventScope | None = None,
    side: Side | None = None,
    unit_ids: tuple[str, ...] | None = None,
    node_ids: tuple[str, ...] | None = None,
    change_kind: UnitRiskEventChangeKind | None = None,
    only_when_overweight: bool | None = None,
) -> WatchlistEventSchedule | OrderEventSchedule | UnitRiskEventSchedule:
    if event_type == "watchlist_event" and watchlist_id is not None and change is not None:
        return WatchlistEventSchedule(mode="watchlist_event", watchlist_id=watchlist_id, change=change)
    if event_type == "order_event" and event_kind is not None:
        return OrderEventSchedule(
            mode="order_event",
            event_kind=event_kind,
            scope=scope or "current_workflow",
            node_ids=node_ids or (),
            unit_ids=unit_ids or (),
            side=side,
        )
    if event_type == "unit_risk_event" and unit_ids is not None:
        return UnitRiskEventSchedule(
            mode="unit_risk_event",
            unit_ids=unit_ids,
            change_kind=change_kind or "any_tightening",
            only_when_overweight=bool(only_when_overweight),
        )

    with service.uow.read() as tx:
        wf = service._require_workflow(tx, workflow_id)
        draft_state = service.store.get_draft_state(tx, workflow_id)
        candidate_graphs: list[Graph] = []
        if draft_state.draft is not None:
            candidate_graphs.append(draft_state.draft.graph)
        rev = service.store.get_revision(tx, workflow_id, wf.revision_id)
        if rev is not None:
            candidate_graphs.append(rev.graph)

    for g in candidate_graphs:
        for n in g.nodes:
            if n.node_id == entry_id and isinstance(n.config, TriggerNode):
                sched = n.config.schedule
                if isinstance(sched, WatchlistEventSchedule):
                    return WatchlistEventSchedule(
                        mode="watchlist_event",
                        watchlist_id=watchlist_id if watchlist_id is not None else sched.watchlist_id,
                        change=change if change is not None else sched.change,
                    )
                if isinstance(sched, OrderEventSchedule):
                    return OrderEventSchedule(
                        mode="order_event",
                        event_kind=event_kind if event_kind is not None else sched.event_kind,
                        scope=scope if scope is not None else sched.scope,
                        node_ids=node_ids if node_ids is not None else sched.node_ids,
                        unit_ids=unit_ids if unit_ids is not None else sched.unit_ids,
                        side=side if side is not None else sched.side,
                    )
                if isinstance(sched, UnitRiskEventSchedule):
                    return UnitRiskEventSchedule(
                        mode="unit_risk_event",
                        unit_ids=unit_ids if unit_ids is not None else sched.unit_ids,
                        change_kind=change_kind if change_kind is not None else sched.change_kind,
                        only_when_overweight=(
                            only_when_overweight if only_when_overweight is not None else sched.only_when_overweight
                        ),
                    )
                raise Rejected(
                    Problem(
                        "invalid",
                        f"入口 {entry_id} 不是事件触发入口，无事件样本可选",
                        workflow_id=workflow_id,
                        entry_id=entry_id,
                    )
                )
    raise Rejected(
        Problem("not_found", f"未在草稿或当前修订中找到入口 {entry_id}", workflow_id=workflow_id, entry_id=entry_id)
    )


def _match_order_schedule(
    workflow_id: str,
    schedule: OrderEventSchedule,
    facts: OrderEventFacts,
) -> bool:
    if facts.event_kind != schedule.event_kind:
        return False
    if schedule.scope == "current_workflow" and facts.source_workflow_id != workflow_id:
        return False
    if schedule.node_ids:
        fact_nodes = set(facts.source_node_ids or (facts.source_node_id,))
        if not (fact_nodes & set(schedule.node_ids)):
            return False
    if schedule.unit_ids and facts.unit_id not in schedule.unit_ids:
        return False
    return not (schedule.side is not None and facts.side != schedule.side)


def _match_unit_risk_schedule(
    schedule: UnitRiskEventSchedule,
    facts: UnitRiskEventFacts,
) -> bool:
    if facts.unit_id not in schedule.unit_ids:
        return False
    if schedule.change_kind == "mode_tightened":
        return facts.change_kind in ("mode_tightened", "any_tightening")
    if schedule.change_kind == "cap_lowered":
        return facts.change_kind in ("cap_lowered", "any_tightening")
    return True


def list_real_event_samples_for_schedule(
    service: WorkflowCommands,
    workflow_id: str,
    entry_id: str,
    schedule: WatchlistEventSchedule | OrderEventSchedule | UnitRiskEventSchedule,
    *,
    limit: int = 20,
) -> EventSamplesResponse:
    """
    查询与指定事件入口规则匹配的近期真实事件记录（按事件原始发生时间倒序）。
    """
    samples: list[DryRunEventSample] = []
    seen_keys: set[str] = set()

    with service.uow.read() as tx:
        recent_events = service.store.list_recent_entry_events(tx, limit=300)
        if isinstance(schedule, WatchlistEventSchedule):
            event_type: EntryEventKind = "watchlist_event"
            for evt in recent_events:
                we = evt.watchlist_event
                if evt.event_type != "watchlist_event" or we is None:
                    continue
                if we.watchlist_id != schedule.watchlist_id or we.change != schedule.change:
                    continue
                if evt.event_id in seen_keys:
                    continue
                seen_keys.add(evt.event_id)
                samples.append(
                    DryRunEventSample(
                        sample_id=evt.event_id,
                        event_type="watchlist_event",
                        event_time=we.event_time,
                        manual=False,
                        label=_format_watchlist_sample_label(we, manual=False),
                        watchlist_event=we,
                    )
                )
        elif isinstance(schedule, UnitRiskEventSchedule):
            event_type = "unit_risk_event"
            for evt in recent_events:
                ur = evt.unit_risk_event
                if evt.event_type != "unit_risk_event" or ur is None:
                    continue
                if not _match_unit_risk_schedule(schedule, ur):
                    continue
                if evt.event_id in seen_keys:
                    continue
                seen_keys.add(evt.event_id)
                samples.append(
                    DryRunEventSample(
                        sample_id=evt.event_id,
                        event_type="unit_risk_event",
                        event_time=ur.event_time,
                        manual=False,
                        label=_format_unit_risk_sample_label(ur, manual=False),
                        unit_risk_event=ur,
                    )
                )
        else:
            event_type = "order_event"
            for evt in recent_events:
                oe = evt.order_event
                if evt.event_type != "order_event" or oe is None:
                    continue
                if not _match_order_schedule(workflow_id, schedule, oe):
                    continue
                dedupe_key = f"{oe.order_id}:{oe.event_kind}:{oe.fill_id or ''}"
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                samples.append(
                    DryRunEventSample(
                        sample_id=evt.event_id,
                        event_type="order_event",
                        event_time=oe.event_time,
                        manual=False,
                        label=_format_order_sample_label(oe, manual=False),
                        order_event=oe,
                    )
                )

            synth_fn = getattr(service.execution, "recent_order_event_facts_in_tx", None)
            if callable(synth_fn):
                synthesized = synth_fn(
                    tx,
                    workflow_id=workflow_id,
                    event_kind=schedule.event_kind,
                    scope=schedule.scope,
                    node_ids=schedule.node_ids,
                    unit_ids=schedule.unit_ids,
                    side=schedule.side,
                    limit=limit * 2,
                )
                for sample_id, oe in synthesized:
                    dedupe_key = f"{oe.order_id}:{oe.event_kind}:{oe.fill_id or ''}"
                    if dedupe_key in seen_keys:
                        continue
                    seen_keys.add(dedupe_key)
                    samples.append(
                        DryRunEventSample(
                            sample_id=sample_id,
                            event_type="order_event",
                            event_time=oe.event_time,
                            manual=False,
                            label=_format_order_sample_label(oe, manual=False),
                            order_event=oe,
                        )
                    )

    samples.sort(key=lambda s: s.event_time, reverse=True)
    return EventSamplesResponse(
        workflow_id=workflow_id,
        entry_id=entry_id,
        event_type=event_type,
        samples=tuple(samples[:limit]),
    )


def list_event_samples(
    service: WorkflowCommands,
    workflow_id: str,
    entry_id: str,
    *,
    event_type: EntryEventKind | None = None,
    watchlist_id: str | None = None,
    change: WatchlistEventChange | None = None,
    event_kind: OrderEventKind | None = None,
    scope: OrderEventScope | None = None,
    side: Side | None = None,
    unit_ids: tuple[str, ...] | None = None,
    node_ids: tuple[str, ...] | None = None,
    change_kind: UnitRiskEventChangeKind | None = None,
    only_when_overweight: bool | None = None,
    limit: int = 20,
) -> EventSamplesResponse:
    """
    列出指定工作流事件入口近期匹配的真实样本，默认第一条为最近匹配记录。
    """
    schedule = _resolve_trigger_schedule(
        service,
        workflow_id,
        entry_id,
        event_type=event_type,
        watchlist_id=watchlist_id,
        change=change,
        event_kind=event_kind,
        scope=scope,
        side=side,
        unit_ids=unit_ids,
        node_ids=node_ids,
        change_kind=change_kind,
        only_when_overweight=only_when_overweight,
    )
    return list_real_event_samples_for_schedule(service, workflow_id, entry_id, schedule, limit=limit)


def _resolve_event_sample_for_entry(
    service: WorkflowCommands,
    workflow_id: str,
    entry_id: str,
    schedule: WatchlistEventSchedule | OrderEventSchedule | UnitRiskEventSchedule,
    sample_input: DryRunEventInput | None,
    now: datetime,
) -> DryRunEventSample:
    if isinstance(schedule, WatchlistEventSchedule):
        if sample_input is not None and sample_input.manual:
            we = sample_input.watchlist_event
            if we is None:
                raise Rejected(
                    Problem(
                        "invalid",
                        "手动股票池事件样本缺少 watchlist_event 载荷",
                        workflow_id=workflow_id,
                        entry_id=entry_id,
                    )
                )
            ev_time = sample_input.event_time or we.event_time
            we = replace(we, event_time=ev_time)
            return DryRunEventSample(
                sample_id=sample_input.sample_id or "manual",
                event_type="watchlist_event",
                event_time=ev_time,
                manual=True,
                label=_format_watchlist_sample_label(we, manual=True),
                watchlist_event=we,
            )
        real_resp = list_real_event_samples_for_schedule(service, workflow_id, entry_id, schedule, limit=50)
        if sample_input is not None and sample_input.sample_id:
            chosen = next((s for s in real_resp.samples if s.sample_id == sample_input.sample_id), None)
            if chosen is not None:
                return chosen
            if sample_input.watchlist_event is not None:
                we = sample_input.watchlist_event
                ev_time = sample_input.event_time or we.event_time
                return DryRunEventSample(
                    sample_id=sample_input.sample_id,
                    event_type="watchlist_event",
                    event_time=ev_time,
                    manual=False,
                    label=_format_watchlist_sample_label(we, manual=False),
                    watchlist_event=replace(we, event_time=ev_time),
                )
            raise Rejected(
                Problem(
                    "not_found",
                    f"未找到指定的真实股票池事件样本 {sample_input.sample_id}",
                    workflow_id=workflow_id,
                    entry_id=entry_id,
                )
            )
        if sample_input is not None and sample_input.watchlist_event is not None:
            we = sample_input.watchlist_event
            ev_time = sample_input.event_time or we.event_time
            return DryRunEventSample(
                sample_id=sample_input.sample_id or "real",
                event_type="watchlist_event",
                event_time=ev_time,
                manual=False,
                label=_format_watchlist_sample_label(we, manual=False),
                watchlist_event=replace(we, event_time=ev_time),
            )
        if real_resp.samples:
            return real_resp.samples[0]
        raise Rejected(
            Problem(
                "missing_input",
                f"入口 {entry_id} 暂无匹配的真实股票池事件记录，请填写手动样本后再试运行",
                workflow_id=workflow_id,
                entry_id=entry_id,
                field="event_sample",
            )
        )

    if isinstance(schedule, UnitRiskEventSchedule):
        if sample_input is not None and sample_input.manual:
            ur = sample_input.unit_risk_event
            if ur is None:
                raise Rejected(
                    Problem(
                        "invalid",
                        "手动单元风控事件样本缺少 unit_risk_event 载荷",
                        workflow_id=workflow_id,
                        entry_id=entry_id,
                    )
                )
            ev_time = sample_input.event_time or ur.event_time or now
            ur = replace(ur, event_time=ev_time)
            return DryRunEventSample(
                sample_id=sample_input.sample_id or "manual",
                event_type="unit_risk_event",
                event_time=ev_time,
                manual=True,
                label=_format_unit_risk_sample_label(ur, manual=True),
                unit_risk_event=ur,
            )
        real_resp = list_real_event_samples_for_schedule(service, workflow_id, entry_id, schedule, limit=50)
        if sample_input is not None and sample_input.sample_id:
            chosen = next((s for s in real_resp.samples if s.sample_id == sample_input.sample_id), None)
            if chosen is not None:
                return chosen
            if sample_input.unit_risk_event is not None:
                ur = sample_input.unit_risk_event
                ev_time = sample_input.event_time or ur.event_time
                return DryRunEventSample(
                    sample_id=sample_input.sample_id,
                    event_type="unit_risk_event",
                    event_time=ev_time,
                    manual=False,
                    label=_format_unit_risk_sample_label(ur, manual=False),
                    unit_risk_event=replace(ur, event_time=ev_time),
                )
            raise Rejected(
                Problem(
                    "not_found",
                    f"未找到指定的真实单元风控事件样本 {sample_input.sample_id}",
                    workflow_id=workflow_id,
                    entry_id=entry_id,
                )
            )
        if sample_input is not None and sample_input.unit_risk_event is not None:
            ur = sample_input.unit_risk_event
            ev_time = sample_input.event_time or ur.event_time
            return DryRunEventSample(
                sample_id=sample_input.sample_id or "real",
                event_type="unit_risk_event",
                event_time=ev_time,
                manual=False,
                label=_format_unit_risk_sample_label(ur, manual=False),
                unit_risk_event=replace(ur, event_time=ev_time),
            )
        if real_resp.samples:
            return real_resp.samples[0]
        raise Rejected(
            Problem(
                "missing_input",
                f"入口 {entry_id} 暂无匹配的真实单元风控事件记录，请填写手动样本后再试运行",
                workflow_id=workflow_id,
                entry_id=entry_id,
                field="event_sample",
            )
        )

    assert isinstance(schedule, OrderEventSchedule)
    if sample_input is not None and sample_input.manual:
        oe = sample_input.order_event
        if oe is None:
            raise Rejected(
                Problem("invalid", "手动委托事件样本缺少 order_event 载荷", workflow_id=workflow_id, entry_id=entry_id)
            )
        ev_time = sample_input.event_time or oe.event_time
        oe = replace(oe, event_time=ev_time)
        return DryRunEventSample(
            sample_id=sample_input.sample_id or "manual",
            event_type="order_event",
            event_time=ev_time,
            manual=True,
            label=_format_order_sample_label(oe, manual=True),
            order_event=oe,
        )
    real_resp = list_real_event_samples_for_schedule(service, workflow_id, entry_id, schedule, limit=50)
    if sample_input is not None and sample_input.sample_id:
        chosen = next((s for s in real_resp.samples if s.sample_id == sample_input.sample_id), None)
        if chosen is not None:
            return chosen
        if sample_input.order_event is not None:
            oe = sample_input.order_event
            ev_time = sample_input.event_time or oe.event_time
            return DryRunEventSample(
                sample_id=sample_input.sample_id,
                event_type="order_event",
                event_time=ev_time,
                manual=False,
                label=_format_order_sample_label(oe, manual=False),
                order_event=replace(oe, event_time=ev_time),
            )
        raise Rejected(
            Problem(
                "not_found",
                f"未找到指定的真实委托事件样本 {sample_input.sample_id}",
                workflow_id=workflow_id,
                entry_id=entry_id,
            )
        )
    if sample_input is not None and sample_input.order_event is not None:
        oe = sample_input.order_event
        ev_time = sample_input.event_time or oe.event_time
        return DryRunEventSample(
            sample_id=sample_input.sample_id or "real",
            event_type="order_event",
            event_time=ev_time,
            manual=False,
            label=_format_order_sample_label(oe, manual=False),
            order_event=replace(oe, event_time=ev_time),
        )
    if real_resp.samples:
        return real_resp.samples[0]
    raise Rejected(
        Problem(
            "missing_input",
            f"入口 {entry_id} 暂无匹配的真实委托事件记录，请填写手动样本后再试运行",
            workflow_id=workflow_id,
            entry_id=entry_id,
            field="event_sample",
        )
    )


class _DryRunExecutor:
    def __init__(
        self,
        service: WorkflowCommands,
        workflow_id: str,
        source_kind: DryRunSourceKind,
        session_id: str,
        entry_node: Node,
        target_node_id: str | None,
        steps: tuple[Step, ...],
        snapshots: dict[str, FormulaSnapshot],
        session: DryRunSession,
        fetched_at: datetime,
        *,
        ephemeral_state_updated: bool,
        event_sample: DryRunEventSample | None = None,
    ) -> None:
        self.service = service
        self.workflow_id = workflow_id
        self.source_kind = source_kind
        self.session_id = session_id
        self.entry_node = entry_node
        assert isinstance(entry_node.config, TriggerNode)
        self.entry_config = entry_node.config
        self.target_node_id = target_node_id
        self.steps = steps
        self.snapshots = snapshots
        self.session = session
        self.fetched_at = fetched_at
        self.ephemeral_state_updated = ephemeral_state_updated
        self.event_sample = event_sample
        self.run_id = f"dry-{identity()}"
        self.deadline = deadline_after(fetched_at, self.entry_config.run_seconds)
        self._rank_backed: dict[tuple[str, str], bool] = {}
        self._source_snapshots: dict[str, frozenset[Security]] = {}
        self._trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation] = {}
        self._trade_sizing: dict[
            str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]
        ] = {}
        self._watchlist_diffs: list[WatchlistDiff] = []
        self._preview_cancels: list[DryRunPreviewCancel] = []
        self._pending_risk_candidates: dict[str, list[UnitRiskConstraint]] = {}
        self._pending_risk_node_actions: dict[str, list[UnitRiskAction]] = {}
        self._error_risk_units: set[str] = set()
        self._start_scalars: dict[tuple[str, str], tuple[ComputedValue, ...]] = {}
        self._start_order_events: dict[tuple[str, str], OrderEventFacts] = {}
        self._start_unit_risk_events: dict[tuple[str, str], UnitRiskEventFacts] = {}
        self._states: dict[str, NodeResult] = {}

    def execute(self) -> DryRunEntryReport:
        cache = RoundCache()
        rows: dict[tuple[str, str], tuple[Member, ...]] = {}
        states: dict[str, NodeResult] = {}
        self._states = states
        port_members_map: dict[str, tuple[DryRunPortMembers, ...]] = {}

        for step in self.steps:
            result_id = f"dryres-{identity()}"
            ports = tuple(
                PortResult(result_id, self.run_id, step.node.node_id, ps.port.port_id, "waiting", 0, 0, 0, None)
                for ps in step.output_ports
            )
            states[step.node.node_id] = NodeResult(
                result_id=result_id,
                run_id=self.run_id,
                node_id=step.node.node_id,
                status="waiting",
                total=0,
                deadline=self.deadline,
                inputs=(),
                snapshot_ids=tuple(self.snapshots[dump(u)].snapshot_id for u in uses(step.node.config)),
                problem=None,
                ports=ports,
                deadline_reason="本轮最长时长",
            )

        for step in self.steps:
            nid = step.node.node_id
            state = states[nid]
            action = _upstream_control_action(
                step,
                states,
                lambda snid, spid: next(
                    (p.status for p in states[snid].ports if p.port_id == spid), states[snid].status
                ),
            )
            if action == "skip":
                status: ResultStatus = "skipped"
                ports = tuple(
                    replace(p, status=status, total=0, skipped_total=0, input_total=0, hit_ratio=None)
                    for p in state.ports
                )
                states[nid] = replace(state, status=status, problem=None, ports=ports)
                continue
            blocked_reason = self._upstream_blocked_reason(step, states) if action == "block" else None
            if blocked_reason is not None:
                status = "blocked"
                ports = tuple(
                    replace(p, status=status, total=0, skipped_total=0, input_total=0, hit_ratio=None)
                    for p in state.ports
                )
                states[nid] = replace(state, status=status, problem=blocked_reason, ports=ports)
                if isinstance(step.node.config, RouteNode) and has_stateful_rules(step.node.config):
                    self._interrupt_ephemeral_route(step.node.node_id, step.node.config)
                continue

            input_total = _input_total(step, rows)

            if not step.node.enabled:
                ports = tuple(
                    replace(p, status="disabled", total=0, skipped_total=0, input_total=input_total, hit_ratio=None)
                    for p in state.ports
                )
                states[nid] = replace(state, status="disabled", input_total=input_total, ports=ports)
                continue

            evidence = Evidence(deadline=self.deadline, deadline_reason="本轮最长时长")
            for inp in step.inputs:
                up = states[inp.source_node_id]
                evidence.tighten(up.deadline, up.deadline_reason or "上游截止")

            try:
                node_res, deliveries = self._run_step(step, state, rows, cache, evidence, input_total)
            except Rejected as exc:
                if isinstance(step.node.config, UnitRiskNode):
                    self._error_risk_units.update(step.node.config.unit_ids)
                err_status: ResultStatus = (
                    "timed_out"
                    if exc.problem.code == "timeout"
                    else "expired"
                    if exc.problem.code == "expired"
                    else "read_failed"
                    if exc.problem.code == "read_failed"
                    else "not_computable"
                    if exc.problem.code in ("missing_input", "history_short", "warmup_short")
                    else "failed"
                )
                prob = replace(exc.problem, node_id=nid)
                ports = tuple(
                    replace(p, status=err_status, total=0, skipped_total=0, input_total=input_total, hit_ratio=None)
                    for p in state.ports
                )
                states[nid] = replace(
                    state,
                    status=err_status,
                    total=0,
                    skipped_total=0,
                    input_total=input_total,
                    deadline=evidence.deadline,
                    deadline_reason=evidence.deadline_reason,
                    inputs=tuple(evidence.stamps.values()),
                    problem=prob,
                    ports=ports,
                )
                if isinstance(step.node.config, RouteNode) and has_stateful_rules(step.node.config):
                    self._interrupt_ephemeral_route(nid, step.node.config)
                continue

            states[nid] = node_res
            if deliveries is not None:
                pm_entries: list[DryRunPortMembers] = []
                for delivery in deliveries:
                    delivered_rows = delivery.delivered + delivery.skipped
                    rows[nid, delivery.port_id] = delivered_rows
                    self._rank_backed[nid, delivery.port_id] = isinstance(step.node.config, SortNode) or (
                        isinstance(step.node.config, (RouteNode, ComputeNode, TakeNode))
                        and bool(step.inputs)
                        and self._rank_backed.get((step.inputs[0].source_node_id, step.inputs[0].source_port_id), True)
                    )
                    pm_entries.append(
                        DryRunPortMembers(
                            port_id=delivery.port_id,
                            members=delivery.delivered,
                            skipped=delivery.skipped,
                        )
                    )
                port_members_map[nid] = tuple(pm_entries)
            elif (
                isinstance(step.node.config, RouteNode)
                and has_stateful_rules(step.node.config)
                and node_res.status not in ("succeeded", "partial")
            ):
                self._interrupt_ephemeral_route(nid, step.node.config)

        preview_plans, preview_skips = self._preview_trade_batch(states, rows)
        preview_unit_risks = self._preview_unit_risks(states)

        ordered_results = tuple(states[s.node.node_id] for s in self.steps)
        active_results = tuple(nr for nr in ordered_results if nr.status != "skipped")
        any_failed = any(nr.status in ("failed", "read_failed", "timed_out", "expired") for nr in active_results)
        any_partial = any(nr.status in ("partial", "blocked", "not_computable") for nr in active_results)
        all_failed = bool(active_results) and all(
            nr.status in ("failed", "read_failed", "timed_out", "expired", "blocked", "not_computable")
            for nr in active_results
        )
        run_status: DryRunStatus
        if all_failed:
            run_status = "failed"
        elif any_failed or any_partial:
            run_status = "partial"
        else:
            run_status = "succeeded"
        first_problem = next((nr.problem for nr in ordered_results if nr.problem is not None), None)

        return DryRunEntryReport(
            workflow_id=self.workflow_id,
            source_kind=self.source_kind,
            session_id=self.session_id,
            entry_id=self.entry_node.node_id,
            entry_name=_node_display_name(self.entry_node),
            target_node_id=self.target_node_id,
            covered_node_ids=tuple(s.node.node_id for s in self.steps),
            status=run_status,
            fetched_at=self.fetched_at,
            event_time=self.event_sample.event_time if self.event_sample is not None else None,
            event_sample_manual=self.event_sample.manual if self.event_sample is not None else False,
            event_sample_id=self.event_sample.sample_id if self.event_sample is not None else None,
            event_sample_label=self.event_sample.label if self.event_sample is not None else None,
            problem=first_problem,
            node_results=ordered_results,
            port_members=port_members_map,
            watchlist_diffs=tuple(self._watchlist_diffs),
            preview_plans=preview_plans,
            preview_skips=preview_skips,
            preview_cancels=tuple(self._preview_cancels),
            preview_unit_risks=preview_unit_risks,
            ephemeral_state_updated=self.ephemeral_state_updated,
        )

    def _upstream_blocked_reason(self, step: Step, states: Mapping[str, NodeResult]) -> Problem | None:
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

    def _check_deadline(self, e: Evidence) -> None:
        if self.service.clock.now() >= e.deadline:
            raise Rejected(Problem("expired", f"已超过{e.deadline_reason}"))

    def _get_ephemeral_route_history(
        self,
        node_id: str,
        port_id: str,
        fingerprint: str,
        trading_day: date,
    ) -> dict[tuple[str, Security], ConditionHistoryRecord]:
        key = (node_id, port_id, fingerprint, trading_day)
        existing = self.session.condition_history.get(key)
        if existing is not None:
            return existing
        with self.service.uow.read() as tx:
            formal = self.service.store.list_condition_history(
                tx, self.workflow_id, node_id, port_id, fingerprint, trading_day
            )
        seeded = dict(formal)
        self.session.condition_history[key] = seeded
        return seeded

    def _interrupt_ephemeral_route(self, node_id: str, config: RouteNode) -> None:
        observed_at = self.service.clock.now()
        trading_day = observed_at.astimezone(BEIJING).date()
        for rule in config.rules:
            if not rule_is_stateful(rule):
                continue
            fp = condition_fingerprint(config, rule, self.snapshots, steps=self.steps, node_id=node_id)
            hist_map = self._get_ephemeral_route_history(node_id, rule.port_id, fp, trading_day)
            for k, h in list(hist_map.items()):
                hist_map[k] = replace(
                    h,
                    streak_count=0,
                    streak_started_at=None,
                    last_status="interrupted",
                    last_observed_at=observed_at,
                )

    def _collect_start_context(
        self, s: Step
    ) -> tuple[tuple[ComputedValue, ...], OrderEventFacts | None, UnitRiskEventFacts | None]:
        scalars: tuple[ComputedValue, ...] = ()
        order_event: OrderEventFacts | None = None
        unit_risk_event: UnitRiskEventFacts | None = None
        for inp in s.start_inputs:
            if inp.source_node_id in self._states:
                up = self._states[inp.source_node_id]
                ps = next((p.status for p in up.ports if p.port_id == inp.source_port_id), up.status)
                if ps not in ("succeeded", "partial"):
                    continue
                scalars = _merge_computed_values(
                    scalars, self._start_scalars.get((inp.source_node_id, inp.source_port_id), ())
                )
                if order_event is None:
                    order_event = self._start_order_events.get((inp.source_node_id, inp.source_port_id))
                if unit_risk_event is None:
                    unit_risk_event = self._start_unit_risk_events.get((inp.source_node_id, inp.source_port_id))
            elif self.event_sample is not None:
                if order_event is None and self.event_sample.order_event is not None:
                    order_event = self.event_sample.order_event
                if unit_risk_event is None and self.event_sample.unit_risk_event is not None:
                    unit_risk_event = self.event_sample.unit_risk_event
        return scalars, order_event, unit_risk_event

    def _run_step(
        self,
        s: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        e: Evidence,
        input_total: int,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...] | None]:
        svc = self.service
        c = s.node.config
        now = self.fetched_at
        day = now.astimezone(BEIJING).date()

        if isinstance(c, TriggerNode):
            return self._run_event_trigger(s, state, e)

        if isinstance(c, RouteNode):
            return self._run_route(s, state, rows, cache, e, input_total)

        if isinstance(c, ComputeNode):
            if c.flow_mode == "control":
                scalars, order_event, unit_risk_event = self._collect_start_context(s)
                members: tuple[Member, ...] = (
                    global_control_member(scalars, order_event=order_event, unit_risk_event=unit_risk_event),
                )
                rank_backed = False
            else:
                inp = s.inputs[0]
                members = rows[inp.source_node_id, inp.source_port_id]
                order_event = None
                unit_risk_event = None
                rank_backed = self._rank_backed.get((inp.source_node_id, inp.source_port_id), True)
            comp = calculate_compute_detailed(
                svc,
                s.node.node_id,
                s.node.name,
                c,
                members,
                self.snapshots,
                cache,
                e,
                self.entry_config.result_seconds,
                lambda: self._check_deadline(e),
                rank_data_backed=rank_backed,
            )
            skipped = tuple(m for m in comp.members if m.problem is not None)
            result = tuple(m for m in comp.members if m.problem is None)
            status: ResultStatus = (
                "not_computable" if (skipped and not result) else ("partial" if skipped else "succeeded")
            )
            problem = skipped[0].problem if status == "not_computable" else None
            self._start_scalars[s.node.node_id, "start"] = comp.scalar_fields
            if order_event is not None:
                self._start_order_events[s.node.node_id, "start"] = order_event
            if unit_risk_event is not None:
                self._start_unit_risk_events[s.node.node_id, "start"] = unit_risk_event
            if c.flow_mode == "control":
                deliveries: tuple[PortDelivery, ...] = (PortDelivery("start", result, skipped),)
            else:
                start_member = global_control_member(
                    comp.scalar_fields, order_event=order_event, unit_risk_event=unit_risk_event
                )
                deliveries = (
                    PortDelivery("out", result, skipped),
                    PortDelivery("start", (start_member,), ()),
                )
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    e,
                    input_total,
                    problem=problem,
                    set_stats=comp.set_stats,
                ),
                deliveries if status in ("succeeded", "partial") else None,
            )

        if isinstance(c, SortNode):
            inp = s.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            sorted_res = calculate_sort(
                svc,
                s.node.node_id,
                c,
                members,
                self.snapshots,
                cache,
                e,
                self.entry_config.result_seconds,
                lambda: self._check_deadline(e),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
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
            deliveries = (PortDelivery(port_id, result, skipped),)
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    e,
                    input_total,
                    problem=problem,
                    set_stats=sorted_res.set_stats,
                ),
                deliveries if status in ("succeeded", "partial") else None,
            )

        if isinstance(c, WatchlistWriteNode):
            return self._run_watchlist_write(s, state, rows, e, input_total)

        if isinstance(c, CancelNode):
            return self._run_cancel_preview(s, state, rows, e, input_total)

        if isinstance(c, UnitRiskNode):
            return self._run_unit_risk_preview(s, state, cache, e, input_total)

        fetched = self._run_basic_step(s, rows, cache, e, now, day)
        if isinstance(fetched, SourceResult):
            prob = fetched.problem or Problem(
                "timeout",
                f"来源 {fetched.plugin_id}/{fetched.strategy_id} 尚未就绪（已累计更新临时观测进度）",
                node_id=s.node.node_id,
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
                    deadline=e.deadline,
                    deadline_reason=e.deadline_reason,
                    inputs=tuple(e.stamps.values()),
                    problem=prob,
                    ports=ports,
                ),
                None,
            )

        if isinstance(c, (SourceNode, WatchlistNode, PositionsNode, OpenOrdersNode, SecuritiesNode)):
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
        if isinstance(c, TradeNode):
            inherit_units = c.unit_scope == "inherit"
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
            if result and c.rule.pricing.mode in ("field", "formula"):
                evaluated = calculate_trade_pricing(
                    svc,
                    s.node.node_id,
                    c,
                    result,
                    self.snapshots,
                    cache,
                    e,
                    self.entry_config.result_seconds,
                    lambda: self._check_deadline(e),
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

        if skipped and not result and not isinstance(c, (SetNode, TakeNode)):
            status = "not_computable"
            problem = skipped[0].problem
        else:
            status = "partial" if skipped else "succeeded"
            problem = None
        port_id = s.output_ports[0].port.port_id if s.output_ports else ""
        deliveries = (PortDelivery(port_id, result, skipped),)
        return (
            self._build_node_result(state, status, deliveries, e, input_total, problem=problem),
            deliveries if status in ("succeeded", "partial") else None,
        )

    def _run_event_trigger(
        self,
        s: Step,
        state: NodeResult,
        e: Evidence,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        svc = self.service
        now = self.fetched_at
        day = now.astimezone(BEIJING).date()
        sample = self.event_sample
        if sample is None:
            raise Rejected(Problem("invalid", "事件入口缺少试运行样本", node_id=s.node.node_id))
        members: list[Member] = []
        if sample.watchlist_event is not None:
            we = sample.watchlist_event
            e.add(Stamp(sample.sample_id, we.event_time, None, day, f"watchlist_event:{we.watchlist_id}"))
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
        elif sample.order_event is not None:
            oe = sample.order_event
            e.add(Stamp(sample.sample_id, oe.event_time, None, day, f"order_event:{oe.order_id}"))
            with svc.uow.read() as tx:
                positions = svc.ledger.positions(tx, (oe.unit_id,))
            e.add(Stamp(identity(), now, None, day, "ledger.positions"), self.entry_config.result_seconds)
            held = next((p for p in positions if p.position.security == oe.security), None)
            holdings: tuple[MemberHolding, ...] = ()
            shares = 0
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
        elif sample.unit_risk_event is not None:
            ur = sample.unit_risk_event
            e.add(Stamp(sample.sample_id, ur.event_time, None, day, f"unit_risk_event:{ur.unit_id}"))
            with svc.uow.read() as tx:
                positions = svc.ledger.positions(tx, (ur.unit_id,))
            e.add(Stamp(identity(), now, None, day, "ledger.positions"), self.entry_config.result_seconds)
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
        if sample.order_event is not None:
            self._start_order_events[s.node.node_id, "start"] = sample.order_event
        ordered = tuple(members)
        deliveries = (PortDelivery("out", ordered), PortDelivery("start", ()))
        return self._build_node_result(state, "succeeded", deliveries, e, 0, total_override=len(ordered)), deliveries

    def _run_route(
        self,
        s: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        e: Evidence,
        input_total: int,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        cfg = s.node.config
        assert isinstance(cfg, RouteNode)
        if cfg.flow_mode == "control":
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
            cfg,
            members,
            self.snapshots,
            cache,
            e,
            self.entry_config.result_seconds,
            lambda: self._check_deadline(e),
            rank_data_backed=rank_backed,
        )
        if routed.gating is not None and has_stateful_rules(cfg):
            observed_at = self.fetched_at
            trading_day = observed_at.astimezone(BEIJING).date()
            fingerprints = {
                rule.port_id: condition_fingerprint(cfg, rule, self.snapshots, steps=self.steps, node_id=s.node.node_id)
                for rule in cfg.rules
                if rule_is_stateful(rule)
            }
            existing_by_port = {
                port_id: self._get_ephemeral_route_history(s.node.node_id, port_id, fp, trading_day)
                for port_id, fp in fingerprints.items()
            }
            gated = apply_route_gating(
                workflow_id=self.workflow_id,
                node_id=s.node.node_id,
                config=cfg,
                gating=routed.gating,
                fingerprints=fingerprints,
                existing_by_port=existing_by_port,
                observed_at=observed_at,
                trading_date=trading_day,
                collapse=_collapse_by_security,
            )
            for h in gated.history_updates:
                key = (h.node_id, h.port_id, h.fingerprint, h.trading_date)
                hist_map = self.session.condition_history.setdefault(key, {})
                hist_map[(h.unit_id, h.security)] = h
            if cfg.flow_mode == "control":
                for ps in s.output_ports:
                    pid = ps.port.port_id
                    if (pid == ROUTE_INCOMPUTABLE_PORT_ID and gated.incomputable) or gated.by_port.get(pid):
                        self._start_scalars[s.node.node_id, pid] = scalars
                        if order_event is not None:
                            self._start_order_events[s.node.node_id, pid] = order_event
                        if unit_risk_event is not None:
                            self._start_unit_risk_events[s.node.node_id, pid] = unit_risk_event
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
                for ps in s.output_ports
            )
            routed_total = len({member.subject for items in gated.by_port.values() for member in items})
            status: ResultStatus = "partial" if gated.skipped else "succeeded"
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    e,
                    input_total,
                    total_override=routed_total,
                    skipped_override=len(gated.skipped),
                    set_stats=routed.set_stats,
                    control_route=cfg.flow_mode == "control",
                ),
                deliveries,
            )

        if cfg.flow_mode == "control":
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
        status = "partial" if routed.skipped else "succeeded"
        routed_total = len({member.subject for items in routed.by_port.values() for member in items})
        return (
            self._build_node_result(
                state,
                status,
                deliveries,
                e,
                input_total,
                total_override=routed_total,
                skipped_override=len(routed.skipped),
                set_stats=routed.set_stats,
                control_route=cfg.flow_mode == "control",
            ),
            deliveries,
        )

    def _run_watchlist_write(
        self,
        s: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        e: Evidence,
        input_total: int,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...] | None]:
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
            deliveries = (PortDelivery("", (), unknown),)
            return (
                self._build_node_result(
                    state, "failed", deliveries, e, input_total, problem=prob, skipped_override=len(unknown)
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
                problem=m.problem or Problem("missing_input", "归属未知", node_id=s.node.node_id, subject=m.subject),
            )
            for m in unknown
        )

        _, scope_key, formal_members = svc.watchlists.read_scope_snapshot(cfg.watchlist_id, now=self.fetched_at)
        wl_key = (cfg.watchlist_id, scope_key)
        existing_members = self.session.watchlists.get(wl_key, formal_members)

        diff, scope_key, next_members = svc.watchlists.preview_write(
            cfg.watchlist_id,
            cfg.operation,
            entries,
            existing_members=existing_members,
            update_existing=cfg.update_existing,
            skipped=skipped_members,
            now=self.fetched_at,
            deadline=e.deadline,
        )
        self.session.watchlists[(cfg.watchlist_id, scope_key)] = next_members
        self._watchlist_diffs.append(diff)

        day = self.fetched_at.astimezone(BEIJING).date()
        e.add(Stamp(identity(), self.fetched_at, None, day, f"dry_watchlist_write:{cfg.watchlist_id}"))
        status: ResultStatus = "partial" if unknown else "succeeded"
        deliveries = (PortDelivery("", definite, unknown),)
        return (
            self._build_node_result(
                state,
                status,
                deliveries,
                e,
                input_total,
                total_override=len(definite),
                skipped_override=len(unknown),
            ),
            deliveries,
        )

    def _run_cancel_preview(
        self,
        s: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        e: Evidence,
        input_total: int,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        svc = self.service
        cfg = s.node.config
        assert isinstance(cfg, CancelNode)
        inp = s.inputs[0]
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
            status: ResultStatus = "not_computable" if skipped else "succeeded"
            deliveries = (PortDelivery("", (), tuple(skipped)),)
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    e,
                    input_total,
                    problem=skipped[0].problem if skipped else None,
                    skipped_override=len(skipped),
                ),
                deliveries,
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
            units = {u.unit_id: u for u in svc.ledger.units(tx, tuple(all_unit_ids))}
            active_cycles = {u.unit_id: u.cycle_id for u in units.values()}
            open_orders = svc.execution.open_orders_in_tx(
                tx,
                unit_ids=tuple(units),
                workflow_id=self.workflow_id if cfg.scope == "current_workflow" else None,
                side=cfg.side,
                active_cycles=active_cycles,
            )

        actions_by_sec: dict[Security, list[MemberCancelAction]] = {}
        for o in open_orders:
            target_uids = member_target_units.get(o.security)
            if not target_uids or o.unit_id not in target_uids:
                continue
            msg = "试运行预览撤单（不会发送正式撤单）"
            wait_s = max(0.0, (self.fetched_at - o.submitted_at).total_seconds())
            action = MemberCancelAction(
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
                outcome="preview",
                reason=msg,
            )
            actions_by_sec.setdefault(o.security, []).append(action)
            self._preview_cancels.append(
                DryRunPreviewCancel(
                    node_id=s.node.node_id,
                    scope=cfg.scope,
                    order_id=o.order_id,
                    unit_id=o.unit_id,
                    security=o.security,
                    side=o.side,
                    limit_price=o.order_price,
                    shares=o.order_shares,
                    filled_shares=o.filled_shares,
                    remaining_shares=o.remaining_shares,
                    order_status=o.status,
                    message=msg,
                )
            )

        delivered: list[Member] = []
        for m in valid_members:
            acts = tuple(actions_by_sec.get(m.security, ()))
            delivered.append(replace(m, cancel_actions=acts))

        day = self.fetched_at.astimezone(BEIJING).date()
        e.add(Stamp(identity(), self.fetched_at, None, day, f"dry_cancel:{cfg.scope}"))
        status = "partial" if skipped else "succeeded"
        deliveries = (PortDelivery("", tuple(delivered), tuple(skipped)),)
        return (
            self._build_node_result(
                state,
                status,
                deliveries,
                e,
                input_total,
                total_override=len(delivered),
                skipped_override=len(skipped),
            ),
            deliveries,
        )

    def _run_basic_step(
        self,
        s: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        e: Evidence,
        now: datetime,
        day: date,
    ) -> tuple[Member, ...] | SourceResult:
        svc = self.service
        c = s.node.config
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
            _, scope_key, formal_members = svc.watchlists.read_scope_snapshot(c.watchlist_id, now=now)
            members = self.session.watchlists.get((c.watchlist_id, scope_key), formal_members)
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
            wait_deadline = self.deadline
            ephemeral_fn = getattr(svc.sources, "candidates_ephemeral", None)
            if callable(ephemeral_fn):
                data: SourceResult = ephemeral_fn(
                    c.plugin_id, c.strategy_id, day, wait_deadline, self.session.source_publications
                )
            else:
                data = svc.sources.candidates(c.plugin_id, c.strategy_id, day, wait_deadline)
            if data.status == "pending":
                return data
            assert data.snapshot_id is not None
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
                    workflow_id=self.workflow_id if c.scope == "current_workflow" else None,
                    side=c.side,
                    active_cycles=active_cycles,
                )
            e.add(Stamp(identity(), now, None, day, "execution.open_orders"), self.entry_config.result_seconds)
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
            e.add(Stamp(identity(), now, None, day, "ledger.positions"), self.entry_config.result_seconds)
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
                self.entry_config.result_seconds,
                lambda: self._check_deadline(e),
                rank_data_backed=self._rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            return members
        return members

    def _run_unit_risk_preview(
        self,
        s: Step,
        state: NodeResult,
        cache: RoundCache,
        e: Evidence,
        input_total: int,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        svc = self.service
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
            self.entry_config.result_seconds,
            lambda: self._check_deadline(e),
            order_event=order_event,
            unit_risk_event=unit_risk_event,
        )
        now = self.fetched_at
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
            self._pending_risk_node_actions[s.node.node_id] = list(err_actions)
            res = replace(
                self._build_node_result(
                    state,
                    "not_computable",
                    (PortDelivery("", ()),),
                    e,
                    input_total,
                    problem=cap_problem,
                    total_override=0,
                    skipped_override=len(err_actions),
                ),
                unit_risk_actions=err_actions,
            )
            return res, (PortDelivery("", ()),)

        actions: list[UnitRiskAction] = []
        for uid in cfg.unit_ids:
            unit = units_by_id.get(uid)
            if unit is None:
                self._error_risk_units.add(uid)
                actions.append(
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
                    workflow_id=self.workflow_id,
                    entry_id=self.entry_node.node_id,
                    trading_mode=cfg.trading_mode,
                    total_position_pct=cap,
                    validity=cfg.validity,
                    trading_date=today,
                    run_id=self.run_id,
                    updated_at=now,
                    label=cfg.label,
                )
            )
            actions.append(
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
        self._pending_risk_node_actions[s.node.node_id] = actions
        e.add(Stamp(identity(), now, None, today, "workflow.unit_risk"), self.entry_config.result_seconds)
        err_count = sum(1 for a in actions if a.outcome == "error")
        status: ResultStatus = (
            "not_computable" if err_count == len(actions) else "partial" if err_count else "succeeded"
        )
        res = replace(
            self._build_node_result(
                state,
                status,
                (PortDelivery("", ()),),
                e,
                input_total,
                total_override=len(actions) - err_count,
                skipped_override=err_count,
            ),
            unit_risk_actions=tuple(actions),
        )
        return res, (PortDelivery("", ()),)

    def _preview_unit_risks(self, states: dict[str, NodeResult]) -> tuple[UnitRiskAction, ...]:
        if not self._pending_risk_node_actions:
            return ()
        svc = self.service
        today = self.fetched_at.astimezone(BEIJING).date()
        all_uids = tuple(dict.fromkeys(a.unit_id for items in self._pending_risk_node_actions.values() for a in items))
        with svc.uow.read() as tx:
            units = {u.unit_id: u for u in svc.ledger.units(tx, all_uids)}
            entry_rec = svc.store.get_entry(tx, self.workflow_id, self.entry_node.node_id)

        projected_by_unit: dict[str, tuple[Literal["preview", "locked"], bool, str | None, TradingMode, Decimal]] = {}
        for uid, items in self._pending_risk_candidates.items():
            if uid in self._error_risk_units or not items:
                continue
            unit = units.get(uid)
            if unit is None:
                continue
            merged = merge_unit_risk_constraints(items)
            other_constraints = tuple(
                c
                for c in unit.risk_constraints
                if not (c.workflow_id == self.workflow_id and c.entry_id == self.entry_node.node_id)
            )
            proj_mode, proj_cap, _, _ = synthesize_unit_risk(
                unit.config,
                unit.manual_override,
                (*other_constraints, merged),
                today,
            )
            authorized = (
                bool(entry_rec.live_authorized if unit.environment == "live" else entry_rec.simulated_authorized)
                if entry_rec is not None
                else False
            )
            if unit.manual_override is not None and unit.manual_override.locked_today:
                projected_by_unit[uid] = (
                    "locked",
                    authorized,
                    "当日人工锁定生效，试运行与正式执行均不覆盖人工设定",
                    proj_mode,
                    proj_cap,
                )
            else:
                reason = "试运行仅预览，未写入真实单元"
                if not authorized:
                    env_name = "实盘" if unit.environment == "live" else "模拟"
                    reason = f"试运行仅预览（当前入口未开启{env_name}交易许可）"
                projected_by_unit[uid] = ("preview", authorized, reason, proj_mode, proj_cap)

        all_actions: list[UnitRiskAction] = []
        for node_id, actions in self._pending_risk_node_actions.items():
            updated_node_actions: list[UnitRiskAction] = []
            for action in actions:
                uid = action.unit_id
                if action.outcome == "error":
                    updated_node_actions.append(action)
                    continue
                if uid in self._error_risk_units:
                    updated_node_actions.append(
                        replace(action, outcome="error", reason="同轮另有控仓节点针对该单元求值失败，将保留原约束")
                    )
                    continue
                proj = projected_by_unit.get(uid)
                if proj is None:
                    updated_node_actions.append(action)
                    continue
                outcome, authorized, reason, proj_mode, proj_cap = proj
                updated_node_actions.append(
                    replace(
                        action,
                        outcome=outcome,
                        authorized=authorized,
                        reason=reason,
                        effective_trading_mode=proj_mode,
                        effective_total_position_pct=proj_cap,
                    )
                )
            states[node_id] = replace(states[node_id], unit_risk_actions=tuple(updated_node_actions))
            all_actions.extend(updated_node_actions)
        return tuple(all_actions)

    def _build_node_result(
        self,
        state: NodeResult,
        status: ResultStatus,
        deliveries: tuple[PortDelivery, ...],
        e: Evidence,
        input_total: int,
        *,
        problem: Problem | None = None,
        total_override: int | None = None,
        skipped_override: int | None = None,
        set_stats: tuple = (),
        control_route: bool = False,
    ) -> NodeResult:
        by_port = {d.port_id: d for d in deliveries}
        ports = tuple(
            PortResult(
                result_id=p.result_id,
                run_id=p.run_id,
                node_id=p.node_id,
                port_id=p.port_id,
                status=(
                    ("succeeded" if p.port_id in by_port and by_port[p.port_id].delivered else "skipped")
                    if control_route and status != "not_computable"
                    else status
                ),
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
            deadline=e.deadline,
            deadline_reason=e.deadline_reason,
            inputs=tuple(e.stamps.values()),
            problem=problem,
            ports=ports,
            set_stats=set_stats,
        )

    def _preview_trade_batch(
        self,
        states: Mapping[str, NodeResult],
        rows: Mapping[tuple[str, str], tuple[Member, ...]],
    ) -> tuple[tuple[Plan, ...], tuple[DryRunPreviewSkip, ...]]:
        svc = self.service
        intents = []
        for step in self.steps:
            n = step.node
            cfg = n.config
            state = states[n.node_id]
            if not isinstance(cfg, TradeNode) or state.status not in ("succeeded", "partial"):
                continue
            valid_members = tuple(m for m in rows[n.node_id, ""] if m.problem is None and not m.trade_restricted)
            unit_secs: dict[str, set[Security]] = {}
            for m in valid_members:
                for uid in trade_member_units(cfg, m):
                    unit_secs.setdefault(uid, set()).add(m.security)
            batch_sizes = Counter({uid: len(secs) for uid, secs in unit_secs.items()})
            evaluated = self._trade_sizing.get(n.node_id, {})
            for seq, m in enumerate(valid_members, 1):
                intents.extend(
                    _trade_intents(
                        n,
                        state,
                        seq,
                        m,
                        pricing_by_pos=self._trade_pricing,
                        evaluated=evaluated,
                        batch_sizes=batch_sizes,
                    )
                )
        if not intents:
            return (), ()
        with svc.uow.read() as tx:
            unit_envs = {
                u.unit_id: u.environment for u in svc.ledger.units(tx, tuple({i.position.unit_id for i in intents}))
            }
        intents = [replace(i, environment=unit_envs.get(i.position.unit_id, "live")) for i in intents]
        batch = Batch(
            f"drybatch-{identity()}",
            self.workflow_id,
            self.run_id,
            tuple(intents),
            self.entry_config.plan_seconds,
        )
        preview_fn = getattr(svc.execution, "preview_batch", None)
        if callable(preview_fn):
            return preview_fn(batch)
        return (), ()


def _capture_formal_watchlist_baseline(
    service: WorkflowCommands,
    graph: Graph,
    fetched_at: datetime,
) -> DryRunSession:
    baseline = DryRunSession()
    if service.watchlists is None:
        return baseline
    wl_ids = sorted(
        {
            n.config.watchlist_id
            for n in graph.nodes
            if isinstance(n.config, (WatchlistNode, WatchlistWriteNode)) and n.config.watchlist_id
        }
    )
    for wid_item in wl_ids:
        try:
            _, scope_key, formal_members = service.watchlists.read_scope_snapshot(wid_item, now=fetched_at)
            baseline.watchlists[(wid_item, scope_key)] = formal_members
        except Rejected:
            continue
    return baseline


def execute_dry_run(
    service: WorkflowCommands,
    manager: DryRunManager,
    workflow_id: str,
    graph: Graph,
    *,
    source_kind: DryRunSourceKind = "draft",
    session_id: str,
    entry_id: str | None = None,
    target_node_id: str | None = None,
    event_sample: DryRunEventInput | None = None,
    event_samples: Mapping[str, DryRunEventInput] | None = None,
) -> DryRunResponse:
    """
    执行工作流试运行：
    - `entry_id == "all"`：从同一正式状态快照独立预览每个入口，绝不写回连续调试会话。
    - 单入口模式：沿用 `(workflow_id, session_id)` 的内存临时股票池、临时来源进度与临时条件历史。
    """
    with service.uow.read() as tx:
        service._require_workflow(tx, workflow_id)

    fetched_at = service.clock.now()
    nodes_by_id = {n.node_id: n for n in graph.nodes}
    trigger_nodes = [n for n in graph.nodes if isinstance(n.config, TriggerNode)]
    if not trigger_nodes:
        raise Rejected(Problem("invalid", "工作流至少需要一个触发入口", workflow_id=workflow_id, field="nodes"))

    if target_node_id is not None and target_node_id not in nodes_by_id:
        raise Rejected(
            Problem(
                "invalid",
                f"未在当前画布中找到目标节点 {target_node_id}",
                workflow_id=workflow_id,
                node_id=target_node_id,
                field="target_node_id",
            )
        )

    mode: Literal["single", "all"]
    selected_entries: list[Node]
    if entry_id == "all":
        mode = "all"
        if target_node_id is not None:
            selected_entries = _covering_entries_for_target(graph, target_node_id)
            if not selected_entries:
                raise Rejected(
                    Problem(
                        "invalid",
                        f"节点 {target_node_id} 未连接到任何触发入口，无法试运行",
                        workflow_id=workflow_id,
                        node_id=target_node_id,
                        field="entry_id",
                    )
                )
        else:
            selected_entries = trigger_nodes
    else:
        mode = "single"
        if entry_id is not None:
            chosen = nodes_by_id.get(entry_id)
            if chosen is None or not isinstance(chosen.config, TriggerNode):
                raise Rejected(
                    Problem(
                        "invalid",
                        f"指定的入口 {entry_id} 不存在或不是触发入口",
                        workflow_id=workflow_id,
                        entry_id=entry_id,
                        field="entry_id",
                    )
                )
            if target_node_id is not None:
                covering = _covering_entries_for_target(graph, target_node_id)
                if all(n.node_id != entry_id for n in covering):
                    raise Rejected(
                        Problem(
                            "invalid",
                            f"入口 {entry_id} 未覆盖目标节点 {target_node_id}",
                            workflow_id=workflow_id,
                            entry_id=entry_id,
                            node_id=target_node_id,
                            field="entry_id",
                        )
                    )
            selected_entries = [chosen]
        elif target_node_id is not None:
            covering = _covering_entries_for_target(graph, target_node_id)
            if len(covering) == 0:
                raise Rejected(
                    Problem(
                        "invalid",
                        f"节点 {target_node_id} 未连接到任何触发入口，无法试运行",
                        workflow_id=workflow_id,
                        node_id=target_node_id,
                        field="entry_id",
                    )
                )
            if len(covering) > 1:
                names = "、".join(_node_display_name(n) for n in covering)
                raise Rejected(
                    Problem(
                        "invalid",
                        f"节点 {target_node_id} 同时被多个入口覆盖（{names}），请指定要试运行的入口",
                        workflow_id=workflow_id,
                        node_id=target_node_id,
                        field="entry_id",
                    )
                )
            selected_entries = covering
        else:
            if len(trigger_nodes) > 1:
                raise Rejected(
                    Problem(
                        "invalid",
                        "当前工作流包含多个触发入口，请选择单个入口或使用全部入口预览",
                        workflow_id=workflow_id,
                        field="entry_id",
                    )
                )
            selected_entries = trigger_nodes

    continuous_session = manager.get_or_create(workflow_id, session_id) if mode == "single" else None
    reports: list[DryRunEntryReport] = []

    pinned_sources, pinned_market, release_pins = pin_providers(service.sources, service.market)
    pinned_service = cast(
        "WorkflowCommands",
        PinnedServiceView(service, sources=pinned_sources, market=pinned_market),
    )
    try:
        all_mode_baseline = (
            _capture_formal_watchlist_baseline(pinned_service, graph, fetched_at) if mode == "all" else DryRunSession()
        )

        for entry_node in selected_entries:
            eid = entry_node.node_id
            assert isinstance(entry_node.config, TriggerNode)
            partial_graph = _extract_partial_graph(graph, eid, target_node_id)
            snapshots: dict[str, FormulaSnapshot] = {}
            with pinned_service.uow.read() as tx:
                ordered, _ = pinned_service._validate_with_signals(tx, workflow_id, partial_graph)
                scopes = entry_scopes(partial_graph, ordered)
                entry_steps_tuple = scopes[eid][1] if eid in scopes else ()
                dry_snap_run_id = f"drysnap-{identity()}"
                preview_snap_fn = getattr(pinned_service.formulas, "preview_snapshot", None)
                for st in entry_steps_tuple:
                    for u in uses(st.node.config):
                        key = dump(u)
                        if key not in snapshots and callable(preview_snap_fn):
                            snapshots[key] = preview_snap_fn(tx, dry_snap_run_id, u)
            pinned_service._validate_sources(workflow_id, partial_graph)

            sample_for_entry: DryRunEventSample | None = None
            if is_event_schedule(entry_node.config.schedule):
                sched = entry_node.config.schedule
                assert isinstance(sched, (WatchlistEventSchedule, OrderEventSchedule, UnitRiskEventSchedule))
                provided = (
                    (event_samples or {}).get(eid)
                    if mode == "all"
                    else (event_sample or (event_samples or {}).get(eid))
                )
                try:
                    sample_for_entry = _resolve_event_sample_for_entry(
                        pinned_service, workflow_id, eid, sched, provided, fetched_at
                    )
                except Rejected as exc:
                    if mode == "all":
                        reports.append(
                            DryRunEntryReport(
                                workflow_id=workflow_id,
                                source_kind=source_kind,
                                session_id=session_id,
                                entry_id=eid,
                                entry_name=_node_display_name(entry_node),
                                target_node_id=target_node_id,
                                covered_node_ids=tuple(st.node.node_id for st in entry_steps_tuple),
                                status="failed",
                                fetched_at=fetched_at,
                                problem=exc.problem,
                                ephemeral_state_updated=False,
                            )
                        )
                        continue
                    raise

            run_session = continuous_session if continuous_session is not None else all_mode_baseline.clone()
            executor = _DryRunExecutor(
                service=pinned_service,
                workflow_id=workflow_id,
                source_kind=source_kind,
                session_id=session_id,
                entry_node=entry_node,
                target_node_id=target_node_id,
                steps=entry_steps_tuple,
                snapshots=snapshots,
                session=run_session,
                fetched_at=fetched_at,
                ephemeral_state_updated=(mode == "single"),
                event_sample=sample_for_entry,
            )
            reports.append(executor.execute())
    finally:
        release_pins()

    return DryRunResponse(
        workflow_id=workflow_id,
        source_kind=source_kind,
        session_id=session_id,
        mode=mode,
        fetched_at=fetched_at,
        reports=tuple(reports),
    )
