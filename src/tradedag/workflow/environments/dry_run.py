from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from threading import Lock
from typing import Any, Literal, Protocol, cast

from tradedag_sdk.types import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Side

from tradedag.advice import AdviceResult, AdviceRouter, AdviceService, EphemeralAdviceProgress
from tradedag.formula.models import Formulas, FormulaSnapshot, PositionContext
from tradedag.kernel import ReadTx, UnitOfWork, deadline_after
from tradedag.market import MarketData
from tradedag.sources import EphemeralPublications, SourceResult, Sources
from tradedag.trading.models import (
    Batch,
    DryRunPreviewSkip,
    Execution,
    FeeRule,
    FillRecord,
    Intent,
    Ledger,
    OpenOrderSnapshot,
    OrderEventFacts,
    OrderEventKind,
    OrderEventScope,
    Plan,
    Position,
    SubmissionPermissions,
    TradingEnvironment,
    Unit,
)
from tradedag.trading.planning.planner import Planner
from tradedag.watchlist import (
    WatchlistDiff,
    WatchlistMember,
    WatchlistService,
    WatchlistSkippedMember,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
)

from .._sql import WorkflowStore
from ..condition_history import RouteGatingInput, apply_route_gating, rule_is_stateful
from ..engine import WorkflowEngine, build_initial_states, sync_ports
from ..graph import Step, entry_scopes, uses
from ..models import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelActionOutcome,
    ConditionHistoryRecord,
    DryRunEntryReport,
    DryRunEventSample,
    DryRunPortMembers,
    DryRunPreviewCancel,
    DryRunResetResult,
    DryRunResponse,
    DryRunSourceKind,
    DryRunStatus,
    EntryEventKind,
    EventSamplesResponse,
    Graph,
    Node,
    NodeResult,
    OrderEventSchedule,
    OrderScope,
    PositionLimitActionRecord,
    PositionLimitDuration,
    PositionLimitOperation,
    ResultStatus,
    RouteNode,
    TriggerNode,
    WatchlistEventChange,
    WatchlistEventFacts,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
    Workflow,
    is_event_schedule,
)
from ..nodes import PortDelivery, collapse_by_security, identity
from .live import pin_providers

_ORDER_EVENT_LABELS: dict[OrderEventKind, str] = {
    "each_fill": "每笔成交",
    "first_fill": "首次成交",
    "all_filled": "全部成交",
    "cancelled_remainder": "已撤余量",
    "rejected_or_unsent": "拒单或未发",
    "any_terminal": "任意终结",
}

_SIDE_LABELS: dict[Side, str] = {"buy": "买入", "sell": "卖出"}


class DryRunHost(Protocol):
    """
    试运行与事件样本查询依赖的工作流服务宿主接口，避免暴露内部存储句柄。
    """

    uow: UnitOfWork
    sources: Sources
    market: MarketData
    formulas: Formulas
    ledger: Ledger
    execution: Execution
    clock: Clock
    watchlists: WatchlistService | None
    advice: AdviceService | AdviceRouter | None

    def require_workflow_in_tx(self, tx: ReadTx, workflow_id: str) -> Workflow: ...

    def validate_graph_in_tx(
        self, tx: ReadTx, workflow_id: str, graph: Graph
    ) -> tuple[tuple[Step, ...], dict[str, set[str]]]: ...

    def validate_sources_for_graph(self, workflow_id: str, graph: Graph) -> None: ...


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


@dataclass
class DryRunSession:
    """
    单个试运行会话的内存隔离态；保存临时股票池、来源快照、仓位建议进度、单元仓位覆盖与条件历史，不写入正式存储。
    """

    watchlists: dict[tuple[str, str], tuple[WatchlistMember, ...]] = field(default_factory=dict)
    source_publications: EphemeralPublications = field(default_factory=EphemeralPublications)
    advice_progress: EphemeralAdviceProgress = field(default_factory=EphemeralAdviceProgress)
    unit_limits: dict[str, tuple[Decimal, Decimal | None, date | None]] = field(default_factory=dict)
    condition_history: dict[tuple[str, str, str, date], dict[tuple[str, Security], ConditionHistoryRecord]] = field(
        default_factory=dict
    )

    def clone(self) -> DryRunSession:
        """
        深拷贝当前内存会话的临时股票池、来源与仓位建议进度、单元仓位覆盖与条件历史，供全入口独立预览使用。
        """
        return DryRunSession(
            watchlists=dict(self.watchlists),
            source_publications=self.source_publications.clone(),
            advice_progress=self.advice_progress.clone(),
            unit_limits=dict(self.unit_limits),
            condition_history={k: dict(v) for k, v in self.condition_history.items()},
        )


def _apply_unit_limit_overlay(
    unit: Unit,
    overrides: Mapping[str, tuple[Decimal, Decimal | None, date | None]],
) -> Unit:
    ov = overrides.get(unit.unit_id)
    if ov is None:
        return unit
    base_pct, daily_pct, daily_dt = ov
    return replace(
        unit,
        config=replace(unit.config, base_position_limit_pct=base_pct),
        daily_position_limit_pct=daily_pct,
        daily_limit_date=daily_dt,
    )


class _DryRunLedgerOverlay:
    def __init__(
        self,
        base: Ledger,
        overrides: Mapping[str, tuple[Decimal, Decimal | None, date | None]],
    ) -> None:
        self._base = base
        self._overrides = overrides

    def units(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...],
    ) -> tuple[Unit, ...]:
        return tuple(_apply_unit_limit_overlay(u, self._overrides) for u in self._base.units(tx, unit_ids))

    def positions(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...],
    ) -> tuple[Position, ...]:
        return self._base.positions(tx, unit_ids)

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        return self._base.fee_rule(tx)

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: Decimal, security: Security) -> Decimal:
        return self._base.cumulative_fee(rule, side, amount, security)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


class _DryRunPreviewGate:
    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions:
        del tx, workflow_id, run_id, now
        return SubmissionPermissions(live=False, simulated=False)

    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        *,
        environment: TradingEnvironment = "live",
    ) -> None:
        del tx, workflow_id, run_id, now, environment


class DryRunManager:
    """
    管理按 `(workflow_id, session_id)` 隔离的内存试运行会话，不落盘，支持随时重置。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._sessions: dict[tuple[str, str], DryRunSession] = {}

    def get_or_create(self, workflow_id: str, session_id: str) -> DryRunSession:
        """
        获取或初始化指定工作流与调试会话对应的内存隔离会话。
        """
        key = (workflow_id, session_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = DryRunSession()
                self._sessions[key] = session
            return session

    def reset(self, workflow_id: str, session_id: str) -> DryRunResetResult:
        """
        丢弃指定试运行调试会话的内存状态并返回是否命中已有会话。
        """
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
    return reached


def _upstream_data_dependencies(graph: Graph, target_node_id: str) -> set[str]:
    nodes = {n.node_id: n for n in graph.nodes}
    incoming_data: dict[str, list[str]] = {}
    for e in graph.edges:
        if e.kind == "data" and e.source_node_id in nodes and e.target_node_id in nodes:
            incoming_data.setdefault(e.target_node_id, []).append(e.source_node_id)
    needed: set[str] = {target_node_id}
    queue: deque[str] = deque([target_node_id])
    while queue:
        cur = queue.popleft()
        for src in incoming_data.get(cur, ()):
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

    keep_nodes = tuple(n for n in graph.nodes if n.node_id in keep_ids)
    keep_edges = tuple(
        e
        for e in graph.edges
        if e.source_node_id in keep_ids
        and e.target_node_id in keep_ids
        and (e.kind == "data" or e.source_node_id == entry_id)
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


def _resolve_trigger_schedule(
    host: DryRunHost,
    store: WorkflowStore,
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
) -> WatchlistEventSchedule | OrderEventSchedule:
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

    with host.uow.read() as tx:
        wf = host.require_workflow_in_tx(tx, workflow_id)
        draft_state = store.get_draft_state(tx, workflow_id)
        candidate_graphs: list[Graph] = []
        if draft_state.draft is not None:
            candidate_graphs.append(draft_state.draft.graph)
        rev = store.get_revision(tx, workflow_id, wf.revision_id)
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


def _match_order_schedule(workflow_id: str, schedule: OrderEventSchedule, facts: OrderEventFacts) -> bool:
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


def list_real_event_samples_for_schedule(
    host: DryRunHost,
    workflow_id: str,
    entry_id: str,
    schedule: WatchlistEventSchedule | OrderEventSchedule,
    *,
    store: WorkflowStore | None = None,
    limit: int = 20,
) -> EventSamplesResponse:
    """
    查询与指定事件入口规则匹配的近期真实事件记录（按事件原始发生时间倒序）。
    """
    active_store = store if store is not None else WorkflowStore()
    samples: list[DryRunEventSample] = []
    seen_keys: set[str] = set()

    with host.uow.read() as tx:
        recent_events = active_store.list_recent_entry_events(tx, limit=300)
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

            synth_fn = getattr(host.execution, "recent_order_event_facts_in_tx", None)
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
    host: DryRunHost,
    workflow_id: str,
    entry_id: str,
    *,
    store: WorkflowStore | None = None,
    event_type: EntryEventKind | None = None,
    watchlist_id: str | None = None,
    change: WatchlistEventChange | None = None,
    event_kind: OrderEventKind | None = None,
    scope: OrderEventScope | None = None,
    side: Side | None = None,
    unit_ids: tuple[str, ...] | None = None,
    node_ids: tuple[str, ...] | None = None,
    limit: int = 20,
) -> EventSamplesResponse:
    """
    列出指定工作流事件入口近期匹配的真实样本，默认第一条为最近匹配记录。
    """
    active_store = store if store is not None else WorkflowStore()
    schedule = _resolve_trigger_schedule(
        host,
        active_store,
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
    )
    return list_real_event_samples_for_schedule(host, workflow_id, entry_id, schedule, store=active_store, limit=limit)


def _resolve_event_sample_for_entry(
    host: DryRunHost,
    store: WorkflowStore,
    workflow_id: str,
    entry_id: str,
    schedule: WatchlistEventSchedule | OrderEventSchedule,
    sample_input: DryRunEventInput | None,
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
        real_resp = list_real_event_samples_for_schedule(host, workflow_id, entry_id, schedule, store=store, limit=50)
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
    real_resp = list_real_event_samples_for_schedule(host, workflow_id, entry_id, schedule, store=store, limit=50)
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


class DryRunRoundEnv:
    """
    内存试运行执行环境，实现 RoundEnvironment 协议；
    只读访问正式账本/委托，将股票池写入与条件历史隔离在 DryRunSession 写时复制层，不落盘且不发单。
    """

    cancel_stamp_source: str = "dry_cancel:{scope}"
    check_trade_deadline_before_plan: bool = False
    use_round_plans: bool = False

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
        workflow_id: str,
        run_id: str,
        entry_id: str,
        entry_config: TriggerNode,
        session: DryRunSession,
        fetched_at: datetime,
        event_sample: DryRunEventSample | None = None,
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
        self.workflow_id = workflow_id
        self.run_id = run_id
        self.entry_id = entry_id
        self.result_seconds = entry_config.result_seconds
        self.plan_seconds = entry_config.plan_seconds
        self.deadline = deadline_after(fetched_at, entry_config.run_seconds)
        self.trading_day_date = fetched_at.astimezone(BEIJING).date()
        self.session = session
        self.fetched_at = fetched_at
        self.event_sample = event_sample
        self.watchlist_diffs: list[WatchlistDiff] = []
        self.preview_cancels: list[DryRunPreviewCancel] = []
        self.preview_plans: tuple[Plan, ...] = ()
        self.preview_skips: tuple[DryRunPreviewSkip, ...] = ()

    def check_interrupt(self) -> None:
        """
        试运行为同步单次执行，无外部中断信号。
        """

    def require_open_trading_day(self, day: date) -> None:
        """
        校验指定日期为可交易日，无法确认或休市时拒绝执行。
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
        返回本次试运行选用的事件样本标识与载荷。
        """
        if self.event_sample is None:
            return None, None, None
        return self.event_sample.sample_id, self.event_sample.watchlist_event, self.event_sample.order_event

    def read_position_context(
        self, pos_key: PositionKey, day: date, last: Decimal | None, *, need_held_days: bool
    ) -> PositionContext:
        """
        只读读取正式账本持仓上下文。
        """
        with self._uow.read() as tx:
            return self._ledger.context(tx, pos_key, day, last, need_held_days=need_held_days)

    def read_unit_positions(self, unit_id: str, *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        只读读取正式账本中指定单元的持仓。
        """
        with self._uow.read() as tx:
            return self._ledger.positions(tx, (unit_id,))

    def read_unit(self, unit_id: str) -> Unit | None:
        """
        只读读取正式账本中指定交易单元并叠加当前试运行会话的内存总仓位上限覆写。
        """
        with self._uow.read() as tx:
            found = self._ledger.units(tx, (unit_id,))
            return _apply_unit_limit_overlay(found[0], self.session.unit_limits) if found else None

    def read_unit_day_start(self, unit_id: str, *, as_of: date) -> dict[PositionKey, int]:
        """
        只读读取指定单元的日初持仓股数。
        """
        with self._uow.read() as tx:
            return self._ledger.day_start_positions(tx, (unit_id,), as_of=as_of)

    def read_unit_trade_fills(self, unit: Unit) -> tuple[FillRecord, ...]:
        """
        只读读取指定单元当前周期内的成交明细。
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
        只读读取指定单元当前周期内的活动委托快照。
        """
        with self._uow.read() as tx:
            return self._execution.open_orders_in_tx(
                tx,
                unit_ids=(unit.unit_id,),
                active_cycles={unit.unit_id: unit.cycle_id},
            )

    def read_source_candidates(self, plugin_id: str, strategy_id: str, day: date, deadline: datetime) -> SourceResult:
        """
        在会话级 EphemeralPublications 隔离层读取来源候选，避免污染正式来源发布表。
        """
        ephemeral_fn = getattr(self.sources, "candidates_ephemeral", None)
        if callable(ephemeral_fn):
            result: SourceResult = ephemeral_fn(plugin_id, strategy_id, day, deadline, self.session.source_publications)
            return result
        return self.sources.candidates(plugin_id, strategy_id, day, deadline)

    def read_position_advice(self, day: date, deadline: datetime) -> AdviceResult:
        """
        在会话级 EphemeralAdviceProgress 隔离层读取当日外部建议仓位，不污染正式进度表。
        """
        if self.advice is None:
            raise Rejected(Problem("missing_input", "未选用仓位建议插件"))
        return self.advice.read_ephemeral(day, deadline, self.session.advice_progress)

    def read_watchlist_members(self, watchlist_id: str, *, now: datetime) -> tuple[WatchlistMember, ...]:
        """
        优先从试运行内存写时复制层读取股票池成员，未覆盖时回退到正式股票池快照。
        """
        if self._watchlists is None:
            raise Rejected(Problem("unsupported", "当前工作台未装配股票池服务"))
        _, scope_key, formal_members = self._watchlists.read_scope_snapshot(watchlist_id, now=now)
        return self.session.watchlists.get((watchlist_id, scope_key), formal_members)

    def read_positions_for_units(self, unit_ids: tuple[str, ...], *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        只读读取正式账本中指定单元列表的持仓。
        """
        with self._uow.read() as tx:
            return self._ledger.positions(tx, unit_ids)

    def read_units(self, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        """
        只读读取正式账本中指定单元列表的定义并叠加试运行内存仓位上限覆写。
        """
        with self._uow.read() as tx:
            return tuple(
                _apply_unit_limit_overlay(u, self.session.unit_limits) for u in self._ledger.units(tx, unit_ids)
            )

    def list_open_orders(
        self, unit_ids: tuple[str, ...], *, workflow_id: str | None, side: Side | None
    ) -> tuple[OpenOrderSnapshot, ...]:
        """
        只读读取符合过滤条件的在途委托。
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
        在内存试运行会话上预览股票池写入并更新写时复制层，不修改正式数据库。
        """
        if self._watchlists is None:
            raise Rejected(Problem("unsupported", "当前工作台未装配股票池服务", node_id=node_id))
        _, scope_key, formal_members = self._watchlists.read_scope_snapshot(watchlist_id, now=now)
        wl_key = (watchlist_id, scope_key)
        existing_members = self.session.watchlists.get(wl_key, formal_members)
        diff, scope_key, next_members = self._watchlists.preview_write(
            watchlist_id,
            operation,
            entries,
            existing_members=existing_members,
            update_existing=update_existing,
            skipped=skipped,
            now=now,
            deadline=deadline,
        )
        self.session.watchlists[(watchlist_id, scope_key)] = next_members
        self.watchlist_diffs.append(diff)
        return diff, f"dry_watchlist_write:{watchlist_id}"

    def prepare_cancel_permissions(self, node_id: str, now: datetime) -> SubmissionPermissions | None:
        """
        试运行撤单仅做预览，不校验实盘权限门控。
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
        记录试运行预览撤单明细，绝不向终端发送真实撤单请求。
        """
        msg = "试运行预览撤单（不会发送正式撤单）"
        self.preview_cancels.append(
            DryRunPreviewCancel(
                node_id=node_id,
                scope=scope,
                order_id=order.order_id,
                unit_id=order.unit_id,
                security=order.security,
                side=order.side,
                limit_price=order.order_price,
                shares=order.order_shares,
                filled_shares=order.filled_shares,
                remaining_shares=order.remaining_shares,
                order_status=order.status,
                message=msg,
            )
        )
        return "preview", msg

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
        在试运行会话内存层更新单元总仓位上限覆写（供同轮及连续试运行读取），不修改正式账本，记录 preview。
        """
        del now
        unit = self.read_unit(unit_id)
        if unit is None:
            raise Rejected(Problem("not_found", f"交易单元 {unit_id} 不存在", node_id=node_id))
        if unit.archived:
            raise Rejected(Problem("blocked", "已归档交易单元不可修改总仓位上限", node_id=node_id))
        prev = unit.effective_position_limit_pct(trading_date)
        has_daily_for_date = unit.daily_position_limit_pct is not None and unit.daily_limit_date == trading_date
        if duration == "today":
            new_daily = target_pct if operation == "set" else min(prev, target_pct)
            if not (operation == "lower_only" and new_daily >= prev and not has_daily_for_date):
                self.session.unit_limits[unit_id] = (unit.config.base_position_limit_pct, new_daily, trading_date)
            applied = new_daily
        else:
            old_base = unit.config.base_position_limit_pct
            if operation == "set":
                self.session.unit_limits[unit_id] = (target_pct, None, None)
                applied = target_pct
            else:
                new_base = min(old_base, target_pct)
                if has_daily_for_date:
                    assert unit.daily_position_limit_pct is not None
                    new_daily = min(unit.daily_position_limit_pct, target_pct)
                    self.session.unit_limits[unit_id] = (new_base, new_daily, trading_date)
                    applied = new_daily
                else:
                    self.session.unit_limits[unit_id] = (
                        new_base,
                        unit.daily_position_limit_pct,
                        unit.daily_limit_date,
                    )
                    applied = new_base
        return PositionLimitActionRecord(
            unit_id=unit.unit_id,
            environment=unit.environment,
            duration=duration,
            operation=operation,
            previous_effective_pct=prev,
            target_pct=target_pct,
            applied_effective_pct=applied,
            outcome="preview",
            reason="试运行预览调整，不修改正式账本",
        )

    def classify_rejected(self, step: Step, exc: Rejected) -> ResultStatus:
        """
        将试运行阶段捕获的业务拒绝映射为节点状态。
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
        试运行不持久化中间 running 状态。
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
        来源或仓位建议未就绪时在试运行中确定性结算为 waiting，不阻塞等待。
        """
        del wait_until, wait_reason
        if isinstance(outcome, AdviceResult):
            default_msg = f"仓位建议 {outcome.plugin_id} 尚未就绪（已累计更新临时观测进度）"
        else:
            default_msg = f"来源 {outcome.plugin_id}/{outcome.strategy_id} 尚未就绪（已累计更新临时观测进度）"
        prob = outcome.problem or Problem("timeout", default_msg, node_id=step.node.node_id)
        settled = replace(state, status="waiting", problem=prob, ports=sync_ports(state, "waiting"))
        return settled, False

    def on_step_idle_wait(self, next_wakeup: datetime) -> None:
        """
        试运行永不休眠等待。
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
        在试运行会话内存层应用有状态分流门控或在异常时中断临时连续计数。
        """
        if gating is not None and isinstance(step.node.config, RouteNode):
            observed_at = self.fetched_at
            trading_day = observed_at.astimezone(BEIJING).date()
            existing_by_port = {
                port_id: self._get_ephemeral_route_history(step.node.node_id, port_id, fp, trading_day)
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
                key = (h.node_id, h.port_id, h.fingerprint, h.trading_date)
                hist_map = self.session.condition_history.setdefault(key, {})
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
                hist_map = self._get_ephemeral_route_history(step.node.node_id, rule.port_id, fp, trading_day)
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
        调用执行服务的只读批次预览接口生成预览计划与跳过原因，不写入正式计划表。
        """
        with self._uow.read() as tx:
            unit_envs = {
                u.unit_id: u.environment for u in self._ledger.units(tx, tuple({i.position.unit_id for i in intents}))
            }
        typed_intents = tuple(replace(i, environment=unit_envs.get(i.position.unit_id, "live")) for i in intents)
        batch = Batch(
            f"drybatch-{identity()}",
            self.workflow_id,
            self.run_id,
            typed_intents,
            plan_seconds,
        )
        if self.session.unit_limits:
            planning_store = getattr(self._execution, "store", None)
            if planning_store is not None:
                planner = Planner(
                    self._uow,
                    _DryRunPreviewGate(),
                    cast(Ledger, _DryRunLedgerOverlay(self._ledger, self.session.unit_limits)),
                    self.market,
                    self.clock,
                    planning_store=planning_store,
                )
                plans, skips = planner.preview_plan(batch)
                self.preview_plans = tuple(plans)
                self.preview_skips = tuple(skips)
                return None
        preview_fn = getattr(self._execution, "preview_batch", None)
        if callable(preview_fn):
            plans, skips = preview_fn(batch)
            self.preview_plans = tuple(plans)
            self.preview_skips = tuple(skips)
        return None

    def on_submission_problem(self, node_id: str, state: NodeResult, problem: Problem) -> NodeResult:
        """
        记录预览批次受阻问题但不落盘。
        """
        return replace(
            state,
            submission_problem=replace(problem, workflow_id=self.workflow_id, node_id=node_id),
        )

    def on_trade_expired_before_plan(self, node_id: str, state: NodeResult) -> NodeResult:
        """
        返回收拢前已过期的交易节点状态。
        """
        return state

    def on_round_finished(
        self,
        status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"],
        failure: Problem | None = None,
    ) -> None:
        """
        试运行结束不落盘。
        """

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
        with self._uow.read() as tx:
            formal = self._store.list_condition_history(
                tx, self.workflow_id, node_id, port_id, fingerprint, trading_day
            )
        seeded = dict(formal)
        self.session.condition_history[key] = seeded
        return seeded


def _capture_formal_watchlist_baseline(
    watchlists: WatchlistService | None,
    graph: Graph,
    fetched_at: datetime,
) -> DryRunSession:
    baseline = DryRunSession()
    if watchlists is None:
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
            _, scope_key, formal_members = watchlists.read_scope_snapshot(wid_item, now=fetched_at)
            baseline.watchlists[(wid_item, scope_key)] = formal_members
        except Rejected:
            continue
    return baseline


def execute_dry_run(
    host: DryRunHost,
    manager: DryRunManager,
    workflow_id: str,
    graph: Graph,
    *,
    store: WorkflowStore | None = None,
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
    active_store = store if store is not None else WorkflowStore()
    with host.uow.read() as tx:
        host.require_workflow_in_tx(tx, workflow_id)

    fetched_at = host.clock.now()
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

    pinned_sources, pinned_market, pinned_advice, release_pins = pin_providers(host.sources, host.market, host.advice)
    try:
        all_mode_baseline = (
            _capture_formal_watchlist_baseline(host.watchlists, graph, fetched_at) if mode == "all" else DryRunSession()
        )

        for entry_node in selected_entries:
            eid = entry_node.node_id
            assert isinstance(entry_node.config, TriggerNode)
            partial_graph = _extract_partial_graph(graph, eid, target_node_id)
            snapshots: dict[str, FormulaSnapshot] = {}
            with host.uow.read() as tx:
                ordered, _ = host.validate_graph_in_tx(tx, workflow_id, partial_graph)
                scopes = entry_scopes(partial_graph, ordered)
                entry_steps_tuple = scopes[eid][1] if eid in scopes else ()
                dry_snap_run_id = f"drysnap-{identity()}"
                preview_snap_fn = getattr(host.formulas, "preview_snapshot", None)
                from ..graph import dump

                for st in entry_steps_tuple:
                    for u in uses(st.node.config):
                        key = dump(u)
                        if key not in snapshots and callable(preview_snap_fn):
                            snapshots[key] = preview_snap_fn(tx, dry_snap_run_id, u)
            host.validate_sources_for_graph(workflow_id, partial_graph)

            sample_for_entry: DryRunEventSample | None = None
            if is_event_schedule(entry_node.config.schedule):
                sched = entry_node.config.schedule
                assert isinstance(sched, (WatchlistEventSchedule, OrderEventSchedule))
                provided = (
                    (event_samples or {}).get(eid)
                    if mode == "all"
                    else (event_sample or (event_samples or {}).get(eid))
                )
                try:
                    sample_for_entry = _resolve_event_sample_for_entry(
                        host, active_store, workflow_id, eid, sched, provided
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
            run_id = f"dry-{identity()}"
            env = DryRunRoundEnv(
                uow=host.uow,
                store=active_store,
                sources=pinned_sources,
                market=pinned_market,
                formulas=host.formulas,
                ledger=host.ledger,
                execution=host.execution,
                clock=host.clock,
                watchlists=host.watchlists,
                workflow_id=workflow_id,
                run_id=run_id,
                entry_id=eid,
                entry_config=entry_node.config,
                session=run_session,
                fetched_at=fetched_at,
                event_sample=sample_for_entry,
                advice=pinned_advice,
            )
            states = build_initial_states(
                entry_steps_tuple,
                run_id=run_id,
                deadline=env.deadline,
                snapshots=snapshots,
                deadline_reason="本轮最长时长",
            )
            outcome = WorkflowEngine(env, entry_steps_tuple, snapshots, states).run()
            ordered_results = tuple(outcome.states[st.node.node_id] for st in entry_steps_tuple)
            port_members_map: dict[str, tuple[DryRunPortMembers, ...]] = {
                nid: tuple(
                    DryRunPortMembers(port_id=d.port_id, members=d.delivered, skipped=d.skipped) for d in deliveries
                )
                for nid, deliveries in outcome.deliveries_by_node.items()
            }
            any_failed = any(nr.status in ("failed", "read_failed", "timed_out", "expired") for nr in ordered_results)
            any_partial = any(nr.status in ("partial", "blocked", "not_computable") for nr in ordered_results)
            all_failed = bool(ordered_results) and all(
                nr.status in ("failed", "read_failed", "timed_out", "expired", "blocked", "not_computable")
                for nr in ordered_results
            )
            run_status: DryRunStatus = (
                "failed" if all_failed else ("partial" if any_failed or any_partial else "succeeded")
            )
            first_problem = next((nr.problem for nr in ordered_results if nr.problem is not None), None)
            reports.append(
                DryRunEntryReport(
                    workflow_id=workflow_id,
                    source_kind=source_kind,
                    session_id=session_id,
                    entry_id=eid,
                    entry_name=_node_display_name(entry_node),
                    target_node_id=target_node_id,
                    covered_node_ids=tuple(st.node.node_id for st in entry_steps_tuple),
                    status=run_status,
                    fetched_at=fetched_at,
                    event_time=sample_for_entry.event_time if sample_for_entry is not None else None,
                    event_sample_manual=sample_for_entry.manual if sample_for_entry is not None else False,
                    event_sample_id=sample_for_entry.sample_id if sample_for_entry is not None else None,
                    event_sample_label=sample_for_entry.label if sample_for_entry is not None else None,
                    problem=first_problem,
                    node_results=ordered_results,
                    port_members=port_members_map,
                    watchlist_diffs=tuple(env.watchlist_diffs),
                    preview_plans=env.preview_plans,
                    preview_skips=env.preview_skips,
                    preview_cancels=tuple(env.preview_cancels),
                    ephemeral_state_updated=(mode == "single"),
                )
            )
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


__all__ = [
    "DryRunEventInput",
    "DryRunHost",
    "DryRunManager",
    "DryRunRoundEnv",
    "DryRunSession",
    "execute_dry_run",
    "list_event_samples",
    "list_real_event_samples_for_schedule",
]
